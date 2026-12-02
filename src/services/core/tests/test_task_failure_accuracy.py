from urllib.error import HTTPError
from types import SimpleNamespace

import pytest

from app.adapters.sources.prepared import PreparedSource
from app.api.main import _job_response
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.knowledge.transcript import transcript_from_text
from app.adapters.summary.openai_compatible import SummaryResult
from app.workflows.analyze import AnalysisWorkflow, SummaryGenerationError


def make_task(tmp_path):
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'tasks.db').as_posix()}")
    workflow = AnalysisWorkflow(store, tmp_path / 'archive')
    transcript = transcript_from_text('用于核对失败阶段的正文。', language='zh')
    source = PreparedSource(
        kind=ContentKind.ARTICLE, title='失败反馈', transcript=transcript,
        content_hash='failure-test', source_path=None, source_url=None,
        acquisition_method='test', platform=SourcePlatform.LOCAL,
    )
    _, _, job = workflow.submit(source, AnalysisSettings(model='test-model'))
    return store, workflow, job, transcript


def configure_summary(store):
    store.set_setting('summary_api_url', 'https://summary.example.test/v1')
    store.set_setting('summary_model', 'test-model')
    store.set_setting('summary_api_key', 'test-key')


def test_subtitle_path_needs_no_asr_and_records_stage_results(tmp_path, monkeypatch):
    store, workflow, job, transcript = make_task(tmp_path)
    configure_summary(store)
    monkeypatch.setattr(workflow, '_transcribe', lambda *_: pytest.fail('ASR must not run'))
    monkeypatch.setattr(workflow, '_summarize_with_ai', lambda *a, **kw: SummaryResult('# 总结', '总结', ()))
    monkeypatch.setattr(workflow, '_generate_introduction_with_ai', lambda *a: '简介')
    try:
        workflow.run(job.id, transcript)
        result = _job_response(store.get_job(job.id))
        assert result.state == 'completed'
        assert result.asr_skipped is True
        assert result.stage_results == dict(source='completed', transcription='skipped', chunking='completed', summary='completed', archive='completed')
    finally:
        workflow.close()


def test_no_subtitle_and_no_asr_stops_at_source(tmp_path, monkeypatch):
    store, workflow, job, _ = make_task(tmp_path)
    configure_summary(store)
    monkeypatch.setattr(workflow, '_transcribe', lambda *_: pytest.fail('ASR must not run'))
    try:
        workflow.run(job.id, None)
        result = _job_response(store.get_job(job.id))
        assert result.failure_stage == 'source'
        assert result.failure_type == 'asr_cloud_not_configured'
        assert '字幕' in result.failure_reason and '语音识别' in result.failure_reason
        assert not result.stage_results
    finally:
        workflow.close()


def test_retry_reuses_text_after_summary_model_change(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api.main import create_app
    from app.workflows import analyze

    client = TestClient(create_app('sqlite:///:memory:', tmp_path / 'archive'))
    client.app.state.rag_service = SimpleNamespace(run_tagging=lambda *_: {'status': 'completed'})
    workflow = client.app.state.workflow
    store = client.app.state.store
    configure_summary(store)
    monkeypatch.setattr(workflow, '_summarize_with_ai', lambda *a, **kw: (_ for _ in ()).throw(SummaryGenerationError('测试总结失败')))
    first = client.post('/api/v1/imports/local', json={'text': '需要保留的原始正文。'})
    assert first.status_code == 201
    first_job = store.get_job(first.json()['job']['id'])
    assert first_job.state == JobState.FAILED
    assert first_job.metadata['resume_checkpoint'] == 'chunks_ready'
    store.set_setting('summary_model', 'new-model')
    monkeypatch.setattr(workflow, '_summarize_with_ai', lambda *a, **kw: SummaryResult('# 新总结', '新总结', ()))
    monkeypatch.setattr(workflow, '_generate_introduction_with_ai', lambda *a: '简介')
    monkeypatch.setattr(analyze.AnalysisWorkflow, '_transcribe', lambda *_: pytest.fail('do not repeat ASR'))
    second = client.post(f'/api/v1/jobs/{first_job.id}/retry')
    assert second.status_code == 200, second.text
    result = client.get(f"/api/v1/jobs/{second.json()['job']['id']}").json()
    assert result['state'] == 'completed'
    assert result['stage_results']['transcription'] == 'reused'
    assert result['stage_results']['chunking'] == 'reused'
    assert second.json()['run']['settings_snapshot']['model'] == 'new-model'
    workflow.close()


def test_link_import_checks_summary_before_downloading(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api import main

    app = main.create_app('sqlite:///:memory:', tmp_path / 'archive')
    monkeypatch.setattr(main, '_prepare_link_sources', lambda **kw: pytest.fail('source download must not run'))
    response = TestClient(app).post('/api/v1/imports/link', json={'url': 'https://www.bilibili.com/video/BV1xx411c7mD'})
    assert response.status_code == 422
    assert '无法开始' in response.json()['detail']
    assert '密钥' in response.json()['detail']
    app.state.workflow.close()


def test_asr_worker_preserves_http_failure_type(monkeypatch):
    from app.adapters.asr import openai_compatible
    from app.workflows.analyze import _asr_process_entry

    class RejectedTranscriber:
        def __init__(self, settings):
            pass

        def transcribe(self, *args, **kwargs):
            raise HTTPError('https://asr.example.test', 401, 'Unauthorized', {}, None)

    messages = []
    connection = SimpleNamespace(send=messages.append, close=lambda: None)
    monkeypatch.setattr(openai_compatible, 'OpenAICompatibleTranscriber', RejectedTranscriber)
    _asr_process_entry(connection, 'cloud', 'audio.wav', None, {}, None, None)
    assert messages[-1]['ok'] is False
    assert messages[-1]['failure_type'] == 'invalid_key'


def test_missing_summary_configuration_stops_before_acquisition(tmp_path, monkeypatch):
    store, workflow, job, transcript = make_task(tmp_path)
    monkeypatch.setattr(workflow, '_transcribe', lambda *_: pytest.fail('ASR must not run'))
    try:
        workflow.run(job.id, transcript, acquire_source=lambda *_: pytest.fail('source must not run'))
        result = _job_response(store.get_job(job.id))
        assert result.state == 'failed'
        assert result.failure_stage == 'queue'
        assert result.failure_type == 'summary_not_configured'
        assert '密钥' in result.failure_reason
        assert result.stage_results == {}
        assert result.recovery_action == 'settings'
    finally:
        workflow.close()


@pytest.mark.parametrize('state,stage', [(JobState.TRANSCRIBING, 'transcription'), (JobState.SUMMARIZING, 'summary'), (JobState.ACQUIRING, 'source')])
def test_http_error_keeps_owning_stage(tmp_path, state, stage):
    store, workflow, job, _ = make_task(tmp_path)
    job.state = state
    job.checkpoint = {'transcription': 'transcribing', 'summary': 'summarizing', 'source': 'source_ready'}[stage]
    store.save_job(job)
    error = RuntimeError('wrapped provider error')
    error.__cause__ = HTTPError('https://example.test', 403, 'Forbidden', {}, None)
    try:
        workflow._mark_failed(job.id, error)
        result = _job_response(store.get_job(job.id))
        assert result.failure_stage == stage
        assert result.failure_type == 'access_denied'
        assert '额度不足' not in result.failure_reason
        assert result.recovery_action != 'retry'
    finally:
        workflow.close()


def test_missing_key_is_not_hidden_by_summary_wrapper(tmp_path):
    store, workflow, job, _ = make_task(tmp_path)
    job.state = JobState.SUMMARIZING
    job.checkpoint = 'summarizing'
    store.save_job(job)
    try:
        workflow._mark_failed(job.id, SummaryGenerationError('总结生成失败：未配置总结模型 API Key，请在设置页配置后重试'))
        result = _job_response(store.get_job(job.id))
        assert result.failure_type == 'summary_not_configured'
        assert '密钥' in result.failure_reason
        assert result.recovery_action == 'settings'
        assert '总结生成失败：' in result.error_message
    finally:
        workflow.close()
