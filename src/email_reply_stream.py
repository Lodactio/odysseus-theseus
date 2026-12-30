"""Stream only the explicitly delimited email body, never model reasoning."""
import json
import re

from src.settings import DEFAULT_SETTINGS


_DEFAULT_MAX_TOKENS = 1536
# Temperature for every AI email reply: manual (streamed or not), background
# draft and MCP. The email_reply_temperature setting overrides it. Retries use
# their own lower value in routes/email/email_routes.py.
EMAIL_REPLY_TEMPERATURE_SETTING = "email_reply_temperature"
DEFAULT_EMAIL_REPLY_TEMPERATURE = DEFAULT_SETTINGS[EMAIL_REPLY_TEMPERATURE_SETTING]
_MAX_TEMPERATURE = 2.0
# Stream read timeout floor; agent_stream_timeout_seconds wins when longer.
_REPLY_TIMEOUT_SECONDS = 120


def email_reply_temperature() -> float:
    """The email reply temperature from settings, within 0..2."""
    try:
        from src.settings import get_setting

        value = float(get_setting(EMAIL_REPLY_TEMPERATURE_SETTING, DEFAULT_EMAIL_REPLY_TEMPERATURE))
    except Exception:
        return DEFAULT_EMAIL_REPLY_TEMPERATURE
    if value != value:  # NaN
        return DEFAULT_EMAIL_REPLY_TEMPERATURE
    return max(0.0, min(value, _MAX_TEMPERATURE))


def reply_body(raw, *, complete=False):
    match = re.search(r'<<<\s*REPLY\s*>>>', raw, re.I)
    if not match:
        return ''
    body = raw[match.end():]
    end = re.search(r'<<<\s*END\s*>>>', body, re.I)
    if complete and not end:
        return ''
    body = body[:end.start()] if end else body.split('<', 1)[0]
    if re.search(r'</?think\b', body, re.I):
        return ''
    return body.strip()


async def stream_reply(candidates, messages, emit, *, max_tokens=_DEFAULT_MAX_TOKENS):
    from src.llm_core import stream_llm
    from src.llm_timeouts import stream_read_timeout
    from src.context.errors import ProviderSerializationError
    read_timeout = stream_read_timeout(_REPLY_TIMEOUT_SECONDS)
    error = 'No usable reply returned'
    for url, model, headers in candidates:
        raw = ''
        visible = ''
        await emit({'type': 'reply', 'text': ''})
        try:
            async for chunk in stream_llm(url, model, messages, headers=headers,
                    temperature=email_reply_temperature(), max_tokens=max_tokens, timeout=read_timeout, thinking_mode='off'):
                for line in chunk.splitlines():
                    if not line.startswith('data: ') or line[6:] == '[DONE]':
                        continue
                    event = json.loads(line[6:])
                    if event.get('error'):
                        if event.get('code') == 'provider_incompatible':
                            raise ProviderSerializationError('The selected provider cannot represent this request faithfully')
                        raise RuntimeError(event['error'])
                    if event.get('thinking'):
                        continue
                    raw += event.get('delta') or ''
                    body = reply_body(raw)
                    if body != visible:
                        visible = body
                        await emit({'type': 'reply', 'text': body})
            if not reply_body(raw, complete=True):
                raise ValueError('Model returned analysis or an incomplete reply, not a finished email')
            return raw, model
        except ProviderSerializationError:
            await emit({'type': 'reply', 'text': ''})
            raise
        except Exception as exc:
            error = str(exc)
            await emit({'type': 'reply', 'text': ''})
    raise ValueError(error)
