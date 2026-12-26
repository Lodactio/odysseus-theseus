"""Semantic email-task scope; narrows capabilities, never grants permissions."""
from src.llm_core import fill_missing_usage
from src.llm_timeouts import quick_llm_timeout
from src.prompts import render_prompt
import json
import time
import copy
import re
from dataclasses import dataclass, replace


_MAX_SUMMARY_CHARS = 1200
_CLASSIFY_TIMEOUT_SECONDS = 20


@dataclass(frozen=True)
class EmailTaskIntent:
    operation: str
    dependencies: tuple[str, ...]
    summary: str
    destination: str = 'chat'
    needs_clarification: bool = False
    requires_content: bool = False


_OPERATIONS = ('draft', 'revise', 'read', 'send', 'other')
_DESTINATIONS = ('chat', 'mailbox')
_DEPENDENCIES = {
    'web': {'web_search', 'web_fetch', 'private_browser'},
    'email': {'list_email_accounts', 'list_emails', 'search_emails', 'read_email',
              'download_attachment'},
    'contacts': {'resolve_contact', 'manage_contact'},
    'documents': {'search_documents', 'read_document'},
}
_DRAFT_TOOLS = {'ask_user', 'update_plan', 'draft_email', 'draft_email_reply',
                'ai_draft_email_reply', 'create_document', 'update_document',
                'edit_document', 'suggest_document'}
_OPEN_EDITOR_TOOLS = {'manage_documents', 'create_document', 'update_document',
                      'edit_document', 'suggest_document'}

EMAIL_COMPOSITION_GUIDANCE = render_prompt('email.composition')

EMAIL_BODY_GUIDANCE = (
    'Complete ready-to-review email body: appropriate greeting, relevant acknowledgment, '
    'requested answer, and known sender sign-off. Use saved writing style and source '
    'context, not verbatim shorthand. Do not invent commitments. Honor explicit requests '
    'for exact wording or no greeting/signature.'
)


def email_composition_schemas(schemas):
    """Keep composition guidance at the argument boundary, including cached MCP schemas."""
    result = copy.deepcopy(schemas)
    for schema in result:
        function = schema.get('function', {})
        name = function.get('name', '').removeprefix('mcp__email__')
        if name not in {'draft_email', 'draft_email_reply'}:
            continue
        props = function.setdefault('parameters', {}).setdefault('properties', {})
        if 'body' in props:
            props['body']['description'] = EMAIL_BODY_GUIDANCE
        if name == 'draft_email_reply':
            function['description'] = (
                'Create an UNSENT threaded reply to an existing email. Use evidenced UID, '
                'account and folder; preserves recipient, subject and threading. Compose '
                'the finished email using source context and saved style.'
            )
        else:
            function['description'] = (
                'Create an UNSENT new-conversation email draft for review. For an existing '
                'thread use draft_email_reply instead. Compose the complete body using saved style.'
            )
    return result


def email_style_context(settings, *, account='', owner=None):
    """Select the current owner's authorized email style, never a global member fallback."""
    from src.document_writing_style import email_style_for_owner
    style = email_style_for_owner(settings, account, owner)
    if not style:
        return None
    from src.prompt_security import untrusted_context_message
    return untrusted_context_message('email writing style', style)


def parse_email_task_intent(value):
    if not isinstance(value, dict) or not isinstance(value.get('operation'), str) or value.get('operation') not in _OPERATIONS:
        raise ValueError('Invalid email task operation')
    dependencies = value.get('dependencies')
    if not isinstance(dependencies, list) or any(
        not isinstance(item, str) or item not in _DEPENDENCIES for item in dependencies
    ):
        raise ValueError('Invalid email task dependencies')
    summary = value.get('summary')
    if not isinstance(summary, str) or len(summary) > _MAX_SUMMARY_CHARS:
        raise ValueError('Invalid email task summary')
    destination = value.get('destination', 'chat')
    clarification = value.get('needs_clarification', False)
    if not isinstance(destination, str) or destination not in _DESTINATIONS or not isinstance(clarification, bool):
        raise ValueError('Invalid email task destination or clarification')
    requires_content = value.get('requires_content', False)
    if not isinstance(requires_content, bool):
        raise ValueError('Invalid source content requirement')
    return EmailTaskIntent(value['operation'], tuple(dict.fromkeys(dependencies)), summary,
                           destination, clarification, requires_content)


def scope_email_tools(schemas, intent, *, active_editor=False):
    if intent.operation == 'read' and intent.dependencies:
        allowed = {tool for dependency in intent.dependencies
                   for tool in _DEPENDENCIES[dependency]}
        if active_editor and intent.dependencies:
            allowed.update(_OPEN_EDITOR_TOOLS)
        if intent.needs_clarification:
            allowed.add('ask_user')
        return [schema for schema in schemas
                if schema['function']['name'].removeprefix('mcp__email__') in allowed]
    if intent.operation not in {'draft', 'revise'}:
        return list(schemas)
    allowed = _DRAFT_TOOLS.union(*(_DEPENDENCIES[d] for d in intent.dependencies))
    # manage_contact is a read-only runtime source for lookups, not a
    # composition tool. Drafts still resolve recipients through resolve_contact.
    allowed.discard('manage_contact')
    if active_editor:
        allowed.update(_OPEN_EDITOR_TOOLS)
    if not intent.needs_clarification:
        allowed.discard('ask_user')
    if intent.destination != 'mailbox':
        allowed.difference_update({'draft_email', 'draft_email_reply', 'ai_draft_email_reply'})
    if not active_editor:
        allowed.difference_update({'create_document', 'update_document', 'edit_document', 'suggest_document'})
    if not intent.dependencies:
        allowed.discard('update_plan')
    return [schema for schema in schemas
            if schema['function']['name'].removeprefix('mcp__email__') in allowed]


# Keep the complete retained dialogue: cutting by message count can orphan an
# answer from its question. Refuse oversized input rather than classify a suffix
# as though it were the whole task. This byte budget is deliberately conservative.
CLASSIFIER_CONTEXT_BYTES = 24000

# The model can produce a structurally valid classification while forgetting
# the source or mistaking a list of message headers for a request for bodies.
_OWN_MAILBOX = re.compile(
    r'\b(?:my|our)\s+(?:(?:last|latest|recent|new|unread|read|first|most|\d+)\s+){0,5}'
    r'(?:e-?mails?|mail|inbox|mailbox)\b', re.IGNORECASE,
)
_MAILBOX_HEADER_LIST = re.compile(
    r'^\s*(?:list|show|display|what(?:\'s| are))\s+(?:me\s+)?(?:my|our)\s+'
    r'(?:(?:last|latest|recent|new|unread|read|first|most|\d+)\s+){0,5}'
    r'(?:e-?mails|messages)\s*'
    r'(?:with\s+(?:(?:sender|subject|date|time|recipient|status)\s*'
    r'(?:(?:,|and)\s*)?)+)?[?.!]*\s*$', re.IGNORECASE,
)
_EMAIL_HEADER_FIELDS = re.compile(r'\b(?:subjects?|senders?|dates?)\b', re.IGNORECASE)
_EMAIL_HEADER_FOLLOWUP = re.compile(r'\b(?:those|these|them|their|same)\b', re.IGNORECASE)
_READ_REQUEST = re.compile(r'^\s*(?:please\s+)?(?:show|list|display|find|search|read|what|how many|are there|do i have)\b', re.IGNORECASE)
_EMAIL_COUNT = re.compile(r'^\s*how many\s+(?:(?:unread|read|new)\s+)?(?:e-?mails|messages)\b',
                          re.IGNORECASE)
_EMAIL_BODY_QUERY = re.compile(
    r'\b(?:mention(?:s|ed|ing)?|body|contents?|amount|owe|says?|said|when|where|why|'
    r'starts?|deadline|attachments?)\b|\bhow much\b|\bwhat time\b',
                               re.IGNORECASE)
_CONTACT_EMAIL_FIELD = re.compile(
    r'\bcontacts?\b[^.!?\n]{0,100}\bemail\b', re.IGNORECASE,
)
_MAILBOX_SOURCE = re.compile(
    r'\b(?:my|our)\s+(?:(?:last|latest|recent|new|unread|read|first|most|\d+)\s+){0,5}'
    r'(?:e-?mails?|inbox|mailbox)\b|\b(?:inbox|mailbox|email\s+history)\b|'
    r'\b(?:e-?mails?|messages?)\s+(?:from|to|sent|received)\b|'
    r'\bemailed?\s+(?:me|us)\b', re.IGNORECASE,
)

EMAIL_TASK_RESPONSE_FORMAT = {
    'type': 'json_schema',
    'json_schema': {
        'name': 'email_task_intent',
        'strict': True,
        'schema': {
            'type': 'object',
            'additionalProperties': False,
            'properties': {
                'operation': {'type': 'string', 'enum': list(_OPERATIONS)},
                'requires_content': {'type': 'boolean'},
                'dependencies': {'type': 'array', 'items': {
                    'type': 'string', 'enum': list(_DEPENDENCIES),
                }},
                'destination': {'type': 'string', 'enum': list(_DESTINATIONS)},
                'needs_clarification': {'type': 'boolean'},
                'summary': {'type': 'string'},
            },
            'required': ['operation', 'requires_content', 'dependencies', 'destination',
                         'needs_clarification', 'summary'],
        },
    },
}


EMAIL_TASK_SCHEMA = EMAIL_TASK_RESPONSE_FORMAT['json_schema']['schema']


async def classify_email_task(client, *, endpoint_url, headers, model, history,
                              supplied_context=None, accounting=None):
    # Use conversational text only, not retrieved pages or tool outputs. Keep
    # text from multimodal messages, so an attached image cannot hide the latest
    # instruction and leave us classifying an earlier task instead.
    dialogue = []
    latest_user_text = ''
    prior_user_text = ''
    for row in history:
        if row.get('role') not in {'user', 'assistant'} or row.get('_harness_control'):
            continue
        if (row.get('metadata') or {}).get('trusted') is False:
            # Current memory and retrieved context are evidence, not user
            # turns. They must not change the task the classifier is routing.
            continue
        content = row.get('content')
        if isinstance(content, list):
            content = '\n'.join(block['text'] for block in content
                                if isinstance(block, dict) and block.get('type') == 'text'
                                and isinstance(block.get('text'), str))
        if isinstance(content, str):
            dialogue.append({'role': row['role'], 'content': content})
            if row['role'] == 'user':
                prior_user_text = latest_user_text
                latest_user_text = content
    payload = json.dumps({'dialogue': dialogue, 'supplied_context': supplied_context},
                         ensure_ascii=False)
    if len(payload.encode('utf-8')) > CLASSIFIER_CONTEXT_BYTES:
        raise ValueError('Email task context exceeds classifier budget')
    started = time.monotonic()
    request_messages = [{'role': 'system', 'content': render_prompt(
        'email.task_intent', operations=', '.join(_OPERATIONS),
        dependencies=', '.join(_DEPENDENCIES), destinations=', '.join(_DESTINATIONS),
    )}, {'role': 'user', 'content': payload}]
    response = await client.post(endpoint_url, headers=headers, timeout=quick_llm_timeout(_CLASSIFY_TIMEOUT_SECONDS, endpoint_url), json={
        'model': model, 'stream': False, 'temperature': 0, 'max_tokens': 500,
        'chat_template_kwargs': {'enable_thinking': False},
        'response_format': EMAIL_TASK_RESPONSE_FORMAT,
        'messages': request_messages,
    })
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError('Invalid classifier response')
    if accounting is not None:
        usage = body.get('usage') or {}
        if not isinstance(usage, dict) or any(
            type(usage.get(key, 0)) is not int or usage.get(key, 0) < 0
            for key in ('prompt_tokens', 'completion_tokens')
        ):
            usage = {}
        source = 'real' if usage else 'unavailable'
        counts = {
            'input_tokens': usage.get('prompt_tokens', 0),
            'output_tokens': usage.get('completion_tokens', 0),
        }
        missing = [
            name for name, key in (('input_tokens', 'prompt_tokens'),
                                   ('output_tokens', 'completion_tokens'))
            if usage and key not in usage
        ]
        if missing:
            # A count the provider left out must not pass for a reported zero.
            source = 'estimated'
            try:
                reply = str(body['choices'][0]['message']['content'] or '')
            except (KeyError, IndexError, TypeError):
                reply = ''
            counts = fill_missing_usage(counts, missing, request_messages, reply)
        accounting.update({
            **counts,
            'usage_source': source,
            'response_time': round(time.monotonic() - started, 3),
        })
    try:
        intent = parse_email_task_intent(json.loads(body['choices'][0]['message']['content']))
        if intent.operation == 'read' and not intent.needs_clarification:
            # In a contact-record question, "email" can name an address field
            # rather than the mailbox as a source. Keep both dependencies when
            # the request also names a mailbox/history source.
            contact_email_field = bool(
                _CONTACT_EMAIL_FIELD.search(latest_user_text)
                and not _MAILBOX_SOURCE.search(latest_user_text)
            )
            if contact_email_field:
                intent = replace(intent, dependencies=tuple(dict.fromkeys(
                    (*[d for d in intent.dependencies if d != 'email'], 'contacts')
                )))
            # Reuse the product's existing source classifier rather than a
            # second vocabulary of mailbox phrases. The classifier has a known
            # gap for possessive single-message questions, so retain that
            # narrow fallback only when it found no competing source family.
            from src.turn_contract import requested_capabilities
            capabilities = requested_capabilities(latest_user_text)
            # A header-only reference can inherit the immediately preceding
            # mailbox read, but an intervening request or a competing source
            # breaks that link. Never infer a read from an earlier write.
            header_followup = (
                not capabilities
                and bool(_EMAIL_HEADER_FIELDS.search(latest_user_text))
                and bool(_EMAIL_HEADER_FOLLOWUP.search(latest_user_text))
                and bool(_READ_REQUEST.match(prior_user_text))
                and requested_capabilities(prior_user_text) == {'email'}
            )
            mailbox_read = not contact_email_field and (capabilities == {'email'} or (
                not capabilities and bool(_OWN_MAILBOX.search(latest_user_text))
            ) or header_followup)
        else:
            mailbox_read = False
        if mailbox_read:
            intent = replace(intent, dependencies=tuple(dict.fromkeys((*intent.dependencies, 'email'))))
            if (not _EMAIL_BODY_QUERY.search(latest_user_text)
                    and (_MAILBOX_HEADER_LIST.fullmatch(latest_user_text)
                         or _EMAIL_HEADER_FIELDS.search(latest_user_text)
                         or _EMAIL_COUNT.match(latest_user_text))):
                intent = replace(intent, requires_content=False)
        return intent
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError('Invalid classifier response') from exc
