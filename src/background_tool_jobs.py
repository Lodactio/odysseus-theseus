"""Persist background results, then deliver once when the origin chat is idle."""
import asyncio
import json
import logging

from core import database
from src.execution.caller import Caller, CallerKind
from src.job_store import JobStore
from src.llm_timeouts import background_llm_timeout
from src.prompts import render_prompt
from src.prompt_security import untrusted_context_message
from src.research_jobs import DELIVER_REPLY, DELIVER_SUMMARY
from src.run_status import RunPhase

logger = logging.getLogger(__name__)


_MAX_REPORT_EXCERPT_CHARS = 18000
_MAX_UNAVAILABLE_CHARS = 2000
# Background job summary call. The LLM timeout is a floor for
# background_llm_timeout_seconds; the outer wait keeps the 15 s margin above it.
_SUMMARY_TIMEOUT_SECONDS = 75
_SUMMARY_MAX_TOKENS = 700
_SUMMARY_LLM_TIMEOUT_SECONDS = 60
_IDLE_POLL_SECONDS = 2


def background_result_context(metadata):
    payload = (metadata or {}).get('background_tool_result')
    if not isinstance(payload, dict):
        return []
    # Persist the whole report, but bound each injected observation. Sources are
    # data, never a new system prompt or permission to run tools.
    report = str(payload.get('report') or '')
    text = report[:_MAX_REPORT_EXCERPT_CHARS]
    if len(report) > _MAX_REPORT_EXCERPT_CHARS:
        text += '\n[Report excerpt truncated; use the research ID to read the saved full report.]'
    sources = json.dumps(payload.get('sources') or [], ensure_ascii=False)[:4000]
    unavailable = payload.get('unavailable') or []
    if unavailable:
        names = json.dumps([item.get('name') for item in unavailable], ensure_ascii=False)
        sources += (f'\nIncomplete coverage: {len(unavailable)} searches or pages could not be reached or read. '
            f'Missing information may exist there:\n{names[:_MAX_UNAVAILABLE_CHARS]}')
    return [untrusted_context_message('completed background research',
        f'Research ID: {payload.get("job_id", "")}\nReport:\n{text}\nSources:\n{sources}')]


def deliver_reply(store, job, report) -> bool:
    """Put research that was started in a chat's research mode into that chat.

    ``report`` is the saved report as a dict. Safe to call again: the message
    is added once.
    """
    if job.phase is RunPhase.SUCCEEDED and (report or {}).get('result'):
        metadata = {'research': True}
        if report.get('sources'):
            metadata['research_sources'] = report['sources']
        if report.get('raw_findings'):
            metadata['research_findings'] = report['raw_findings']
        return store.deliver(job, report['result'], metadata)
    # The open chat shows Stop and errors itself. After a restart nothing is
    # open any more, so an error needs a message.
    if job.error and job.phase is not RunPhase.CANCELLED and job.claim_number > 1:
        return store.deliver(job, job.error.message, {'research': True})
    store.discard_delivery(job.id)
    return False


class BackgroundToolJobs:
    """Brings finished research back to the chat it was started from.

    The jobs themselves are in ``src/job_store.py``; there is no second record.
    """

    def __init__(self, *, is_busy, summarize=None, session_manager=None, research_handler=None,
                 summary_timeout=None, store=None):
        self.is_busy = is_busy
        self.summarize = summarize or self._summarize
        self.session_manager = session_manager
        self.research_handler = research_handler
        self.summary_timeout = summary_timeout
        self.store = store or JobStore()
        self._lock = asyncio.Lock()

    def _summary_wait_seconds(self, session) -> float:
        """Outer wait for one summary: the LLM call's timeout plus the old margin."""
        if self.summary_timeout is not None:
            return self.summary_timeout
        llm = background_llm_timeout(_SUMMARY_LLM_TIMEOUT_SECONDS, getattr(session, "endpoint_url", None))
        return llm + (_SUMMARY_TIMEOUT_SECONDS - _SUMMARY_LLM_TIMEOUT_SECONDS)

    def list_for_chat(self, session_id, owner):
        caller = Caller(owner, CallerKind.APP)
        jobs = self.store.for_chat(session_id, caller, DELIVER_SUMMARY)
        result = []
        for job in jobs:
            item = {'id': job.subject, 'tool': job.kind, 'query': job.input.objective,
                    'status': job.delivery_status if job.finished else 'running',
                    'rounds': job.input.options.get('max_rounds')}
            if job.finished:
                data = job.result.data if job.result else {}
                unavailable = len(job.result.unavailable) if job.result else 0
                item['source_count'] = data.get('source_count') or 0
                if unavailable:
                    item['unavailable_count'] = unavailable
                item['outcome'] = ('error' if job.phase is not RunPhase.SUCCEEDED else
                    'complete' if item['source_count'] else
                    'sources_unavailable' if unavailable else 'no_sources')
            else:
                item['progress'] = {key: job.progress[key] for key in
                    ('phase', 'round', 'queries', 'total_sources', 'total_findings') if key in job.progress}
            if job.message_id:
                with database.SessionLocal() as db:
                    message = db.get(database.ChatMessage, job.message_id)
                    if message:
                        meta = json.loads(message.meta_data or '{}')
                        meta.pop('background_tool_result', None)  # polling needs no report-sized payload
                        item['message'] = {'role': message.role, 'content': message.content,
                            'metadata': {**meta, '_db_id': message.id}}
            result.append(item)
        return result

    def _saved_report(self, job):
        return (self.research_handler.load_report(job.subject) if self.research_handler else None) or {}

    def _payload(self, job):
        """What the chat's model and later turns read about the finished job."""
        saved = self._saved_report(job) if job.phase is RunPhase.SUCCEEDED else {}
        report = str(saved.get('result') or '')
        error = not report.strip()
        if error:
            report = job.error.message if job.error else 'Research finished without a usable report.'
        return {
            'job_id': job.subject, 'query': job.input.objective, 'report': report,
            'sources': saved.get('sources') or [], 'error': error,
            'rounds': job.input.options.get('max_rounds'),
            'unavailable': job.result.to_dict()['unavailable'] if job.result else [],
        }

    async def _summarize(self, session, payload):
        from src.llm_core import llm_call_async
        headers = {}
        if self.session_manager:
            current = self.session_manager.get_session(session.id)
            if current.owner != session.owner:
                raise ValueError('Origin owner changed')
            headers = current.headers or {}
        instruction = render_prompt(
            "runtime.research_summary",
            scope="Identify this as a quick research pass." if payload.get('rounds') in (1, 2) else "",
        )
        return await llm_call_async(session.endpoint_url, session.model,
            [{'role': 'system', 'content': instruction},
             *background_result_context({'background_tool_result': payload}),
             {'role': 'user', 'content': 'Discuss the completed research: ' + payload['query']}],
            headers=headers, temperature=0, max_tokens=_SUMMARY_MAX_TOKENS, timeout=background_llm_timeout(_SUMMARY_LLM_TIMEOUT_SECONDS, session.endpoint_url), max_retries=1,
            thinking_mode='off', workload='background', session_id=session.id)

    async def tick(self):
        async with self._lock:
            for job in self.store.undelivered():
                try:
                    if job.delivery == DELIVER_REPLY:
                        if not (job.chat_id and self.is_busy(job.chat_id)):
                            deliver_reply(self.store, job, self._saved_report(job))
                    else:
                        await self._deliver_summary(job)
                except Exception:
                    logger.exception('Could not deliver job %s to its chat', job.id)

    async def _deliver_summary(self, job):
        if job.chat_id is None:
            self.store.discard_delivery(job.id)
            return
        if self.is_busy(job.chat_id):
            return
        with database.SessionLocal() as db:
            session = db.get(database.Session, job.chat_id)
            if not session or (session.owner or '') != job.owner:
                self.store.discard_delivery(job.id)
                return
            payload = self._payload(job)
            summary = job.delivery_text
            if not summary:
                if payload['error']:
                    summary = payload['report']
                else:
                    try:
                        summary = await asyncio.wait_for(self.summarize(session, payload), timeout=self._summary_wait_seconds(session))
                    except Exception:
                        logger.warning('Background result summary unavailable for job %s', job.id)
                        summary = 'Research finished, but I could not generate its chat summary. The report is available below.'
                if not str(summary or '').strip():
                    summary = 'Research finished; open the report below to read its findings.'
                from src.research_utils import strip_thinking
                summary = strip_thinking(str(summary)).strip() or 'The report is available below.'
                self.store.save_delivery_text(job.id, summary)
        # A foreground reply may have started during inference.
        if self.is_busy(job.chat_id):
            return
        if not payload['error']:
            summary += f'\n\n[Open research report](#research-{job.subject})'
        self.store.deliver(job, summary, {'background_job_id': job.subject, 'background_tool_result': payload})

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception('Background tool delivery tick failed')
            await asyncio.sleep(_IDLE_POLL_SECONDS)
