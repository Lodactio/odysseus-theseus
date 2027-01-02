import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core import database
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.job import JobInput, JobResult, UnavailableSource
from src.job_store import JobStore
from src.research_jobs import DELIVER_REPLY, DELIVER_SUMMARY, RESEARCH_KIND
from src.run_status import RunPhase


@pytest.fixture
def store(tmp_path, monkeypatch):
    engine = create_engine(f'sqlite:///{tmp_path / "jobs.db"}')
    database.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(database, 'SessionLocal', factory)
    with factory() as db:
        for sid, owner in [('origin', 'alice'), ('other', 'alice'), ('foreign', 'bob')]:
            db.add(database.Session(id=sid, owner=owner, name=sid, model='test', endpoint_url='http://model.test'))
        db.commit()
    yield factory
    engine.dispose()


class _Reports:
    """The saved reports, as ResearchHandler.load_report() returns them."""

    def __init__(self):
        self.saved = {}

    def load_report(self, research_id):
        return self.saved.get(research_id)


def _start(research_id, query='query', *, delivery=DELIVER_SUMMARY, runner='test'):
    store = JobStore()
    job, _ = store.start(
        RESEARCH_KIND, Caller('alice', CallerKind.AGENT, chat_id='origin'),
        JobInput(query, options={'max_rounds': 2}), subject=research_id, delivery=delivery)
    return store.claim(job, runner)


def _finish(claim, research_id, report='', sources=(), *, reports=None, error=None, unavailable=()):
    if error:
        JobStore().finish(claim, RunPhase.FAILED, error=ExecutionError(ErrorCode.TIMED_OUT, error))
        return
    reports.saved[research_id] = {'result': report, 'sources': list(sources)}
    JobStore().finish(claim, RunPhase.SUCCEEDED,
                      result=JobResult({'source_count': len(sources)}, tuple(unavailable)))


@pytest.mark.asyncio
async def test_background_result_returns_once_to_origin_after_foreground_finishes(store):
    from src.background_tool_jobs import BackgroundToolJobs
    busy = {'origin'}
    calls = []
    async def summarize(session, payload):
        calls.append(payload)
        return 'The trial measured a 17% improvement.'
    reports = _Reports()
    jobs = BackgroundToolJobs(is_busy=lambda sid: sid in busy, summarize=summarize, research_handler=reports)
    claim = _start('rp-fixture', 'trial findings')
    _finish(claim, 'rp-fixture', 'Results: 17% improvement.', [{'url': 'https://example.org/trial'}], reports=reports)
    await jobs.tick()
    assert jobs.list_for_chat('origin', 'alice')[0]['status'] == 'ready'
    assert not calls
    busy.clear()
    await jobs.tick()
    await jobs.tick()
    result = jobs.list_for_chat('origin', 'alice')
    assert len(calls) == 1
    assert result[0]['status'] == 'delivered'
    assert '17%' in result[0]['message']['content']
    assert '#research-rp-fixture' in result[0]['message']['content']
    assert jobs.list_for_chat('other', 'alice') == []
    assert jobs.list_for_chat('origin', 'bob') == []
    # A new worker models a server restart.
    again = BackgroundToolJobs(is_busy=lambda sid: False, summarize=summarize, research_handler=reports)
    await again.tick()
    assert again.list_for_chat('origin', 'alice') == result


def test_chat_cards_expose_small_progress_and_honest_outcomes(store):
    from src.background_tool_jobs import BackgroundToolJobs
    reports = _Reports()
    jobs = BackgroundToolJobs(is_busy=lambda sid: False, research_handler=reports)
    claim = _start('rp-card', 'topic')
    JobStore().renew(claim, events=[{'phase': 'reading', 'round': 1, 'total_sources': 3,
                                     'private_internal_data': 'must not be polled'}])
    result = jobs.list_for_chat('origin', 'alice')[0]
    assert (result['status'], result['query'], result['rounds']) == ('running', 'topic', 2)
    assert result['progress'] == {'phase': 'reading', 'round': 1, 'total_sources': 3}
    _finish(claim, 'rp-card', 'No information could be gathered.', reports=reports)
    result = jobs.list_for_chat('origin', 'alice')[0]
    assert result['outcome'] == 'no_sources'
    assert result['source_count'] == 0
    assert 'payload' not in result
    assert jobs.list_for_chat('origin', 'bob') == []


@pytest.mark.asyncio
async def test_unreachable_sources_are_not_reported_as_nothing_found(store):
    from src.background_tool_jobs import BackgroundToolJobs, background_result_context
    seen = []
    async def summarize(session, payload):
        seen.append(payload)
        return 'Two searches failed.'
    reports = _Reports()
    jobs = BackgroundToolJobs(is_busy=lambda sid: False, summarize=summarize, research_handler=reports)
    _finish(_start('rp-down'), 'rp-down', 'No information could be gathered.', reports=reports,
            unavailable=[UnavailableSource('first query', 'timed out', 'web_search'),
                         UnavailableSource('https://example.org/page', 'HTTP 503', 'web_fetch')])
    row = jobs.list_for_chat('origin', 'alice')[0]
    assert (row['outcome'], row['unavailable_count']) == ('sources_unavailable', 2)
    await jobs.tick()
    context = str(background_result_context({'background_tool_result': seen[0]}))
    assert 'Incomplete coverage: 2 searches or pages' in context
    assert 'https://example.org/page' in context


@pytest.mark.asyncio
async def test_research_mode_report_becomes_the_reply_once(store):
    from src.background_tool_jobs import BackgroundToolJobs
    reports = _Reports()
    busy = {'origin'}
    jobs = BackgroundToolJobs(is_busy=lambda sid: sid in busy, research_handler=reports)
    _finish(_start('origin', delivery=DELIVER_REPLY), 'origin', 'The full report.',
            [{'url': 'https://example.org/a'}], reports=reports)
    assert jobs.list_for_chat('origin', 'alice') == []  # it is no card
    await jobs.tick()
    busy.clear()
    await jobs.tick()
    await jobs.tick()
    with store() as db:
        message = db.query(database.ChatMessage).filter_by(session_id='origin').one()
        assert message.content == 'The full report.'
        assert json.loads(message.meta_data)['research_sources'] == [{'url': 'https://example.org/a'}]
        assert db.get(database.Session, 'origin').message_count == 1


@pytest.mark.asyncio
async def test_foreground_can_start_during_summary_and_delivery_waits(store):
    from src.background_tool_jobs import BackgroundToolJobs, background_result_context
    from core.models import Session, ChatMessage
    from src.clean_agent_preview import conversation
    busy = set()
    async def summarize(session, payload):
        busy.add('origin')
        return 'Quick findings.'
    reports = _Reports()
    jobs = BackgroundToolJobs(is_busy=lambda sid: sid in busy, summarize=summarize, research_handler=reports)
    _finish(_start('rp-second', 'evidence'), 'rp-second', 'The hidden measurement is 314.',
            [{'url': 'https://example.org/evidence'}], reports=reports)
    await jobs.tick()
    assert jobs.list_for_chat('origin', 'alice')[0]['status'] == 'ready'
    busy.clear()
    await jobs.tick()
    assert jobs.list_for_chat('origin', 'alice')[0]['status'] == 'delivered'
    with store() as db:
        saved = db.query(database.ChatMessage).filter_by(session_id='origin').one()
        metadata = json.loads(saved.meta_data)
    session = Session(id='origin', name='test', endpoint_url='test', model='test', history=[
        ChatMessage('user', 'research evidence'), ChatMessage('assistant', 'Quick findings.', metadata),
    ])
    assert '314' in str(session.get_context_messages())
    assert '314' in str(conversation(session, [{'role': 'user', 'content': 'What was measured?'}]))
    assert '314' in str(background_result_context(metadata))


@pytest.mark.asyncio
async def test_foreign_or_deleted_chat_never_receives_result(store):
    from src.background_tool_jobs import BackgroundToolJobs
    async def summarize(*args): raise AssertionError('must not run')
    reports = _Reports()
    jobs = BackgroundToolJobs(is_busy=lambda sid: False, summarize=summarize, research_handler=reports)
    with pytest.raises(ExecutionError) as refused:
        JobStore().start(RESEARCH_KIND, Caller('alice', CallerKind.AGENT, chat_id='foreign'),
                         JobInput('query'), delivery=DELIVER_SUMMARY)
    assert refused.value.code is ErrorCode.NOT_ALLOWED
    _finish(_start('rp-deleted'), 'rp-deleted', 'body', reports=reports)
    with store() as db:
        db.delete(db.get(database.Session, 'origin'))
        db.commit()
    await jobs.tick()
    assert jobs.list_for_chat('origin', 'alice') == []


@pytest.mark.asyncio
@pytest.mark.parametrize('origin,requested,expected', [('origin', None, 2), ('origin', 0, 20), (None, None, 20)])
async def test_research_start_binds_owner_and_uses_quick_chat_default_only(store, monkeypatch, origin, requested, expected):
    from fastapi import FastAPI
    import httpx
    from routes.research import research_routes
    from src.background_tool_jobs import BackgroundToolJobs
    monkeypatch.setenv('AUTH_ENABLED', 'false')
    monkeypatch.setattr(research_routes, 'resolve_endpoint', lambda *a, **kw: ('http://model.test', 'test', {}))
    started = []
    class ResearchService:
        def start_research(self, **kwargs):
            started.append(kwargs)
            return {'session_id': kwargs['session_id'], 'status': 'running'}
    app = FastAPI()
    app.state.background_tool_jobs = BackgroundToolJobs(is_busy=lambda sid: False)
    @app.middleware('http')
    async def identify(request, call_next):
        request.state.current_user = 'alice'
        return await call_next(request)
    app.include_router(research_routes.setup_research_routes(ResearchService()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        body = {'query': 'fixture'}
        if origin: body['origin_chat_id'] = origin
        if requested is not None: body['max_rounds'] = requested
        response = await client.post('/api/research/start', json=body)
        assert response.status_code == 200, response.text
        assert started[0]['max_rounds'] == expected
        assert started[0]['chat_id'] == origin
        assert started[0]['delivery'] == (DELIVER_SUMMARY if origin else None)
        assert started[0]['account_id'] is None  # auth-disabled starts invent no UUID
        blocked = await client.post('/api/research/start', json={'query': 'fixture', 'origin_chat_id': 'foreign'})
        assert blocked.status_code == 404
        assert len(started) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('rounds', [None, 0, 5])
async def test_tool_cannot_spoof_origin_and_defaults_to_two_rounds(monkeypatch, rounds):
    import httpx
    from src.tools.research import do_trigger_research
    posted = []
    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, **kwargs):
            posted.append({'json': kwargs['json'], 'headers': kwargs['headers']})
            return httpx.Response(200, json={'session_id': 'rp-fixture'})
    monkeypatch.setattr(httpx, 'AsyncClient', Client)
    from dataclasses import replace
    from types import SimpleNamespace
    from src.agent_runtime.authority import RequestAuthority, bind_request_authority
    from src.research_jobs import RESEARCH_OWNER_CREATED_HEADER

    stamp = 7.0
    account = "0ce7b7d8-285e-4e51-a1b0-8f1e2c21db1c"
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr("core.auth.get_auth_manager", lambda: SimpleNamespace(
        is_configured=True,
        get_user_created_stamp=lambda owner: stamp,
        signed_in_account_id=lambda username, created=None: account if created == stamp else None,
    ))
    arguments = {'topic': 'AI', 'origin_chat_id': 'foreign', 'owner_created': 1.0}
    if rounds is not None: arguments['max_rounds'] = rounds
    with bind_request_authority(replace(RequestAuthority.empty(owner='alice'), owner_created=stamp)):
        result = await do_trigger_research(json.dumps(arguments),
            owner='alice', chat_session_id='origin')
    assert result['exit_code'] == 0
    expected = {'query': 'AI', 'origin_chat_id': 'origin', 'max_rounds': 2 if rounds is None else rounds}
    # No max_time: the research route derives it from research_run_timeout_seconds.
    assert posted[0]['json'] == expected
    assert posted[0]['headers'][RESEARCH_OWNER_CREATED_HEADER] == repr(stamp)


@pytest.mark.asyncio
async def test_summary_makes_an_actual_model_request(monkeypatch):
    import httpx
    from types import SimpleNamespace
    from src import llm_core
    from src.background_tool_jobs import BackgroundToolJobs
    requests = []
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': 'Aster measured 17% improvement.'}}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(llm_core, '_get_http_client', lambda: client)
        session = SimpleNamespace(id='summary-fixture', endpoint_url='http://summary-model.test/v1/chat/completions', model='fixture')
        result = await BackgroundToolJobs(is_busy=lambda sid: False)._summarize(session, {
            'job_id': 'rp-summary', 'query': 'Aster trial', 'report': 'Aster improved 17%.', 'sources': [], 'rounds': 2,
        })
    assert len(requests) == 1
    assert '17%' in result
    assert 'Aster improved 17%' in str(requests[0]['messages'])
    assert not requests[0].get('tools')


@pytest.mark.asyncio
async def test_failed_job_returns_honest_notice_without_model_summary(store):
    from src.background_tool_jobs import BackgroundToolJobs
    async def summarize(*args): raise AssertionError('No report to summarize')
    jobs = BackgroundToolJobs(is_busy=lambda sid: False, summarize=summarize)
    _finish(_start('rp-error'), 'rp-error', error='Research timed out before collecting evidence.')
    await jobs.tick()
    row = jobs.list_for_chat('origin', 'alice')[0]
    assert row['status'] == 'delivered'
    assert row['message']['content'] == 'Research timed out before collecting evidence.'
    assert '#research-' not in row['message']['content']


@pytest.mark.asyncio
async def test_unavailable_summary_model_cannot_stall_delivery_forever(store):
    import asyncio
    from src.background_tool_jobs import BackgroundToolJobs
    async def hanging_model(*args): await asyncio.Future()
    reports = _Reports()
    jobs = BackgroundToolJobs(is_busy=lambda sid: False, summarize=hanging_model, summary_timeout=0.01,
                              research_handler=reports)
    _finish(_start('rp-timeout'), 'rp-timeout', 'The preserved source report.', reports=reports)
    await jobs.tick()
    row = jobs.list_for_chat('origin', 'alice')[0]
    assert row['status'] == 'delivered'
    assert 'could not generate' in row['message']['content']
    assert '#research-rp-timeout' in row['message']['content']
