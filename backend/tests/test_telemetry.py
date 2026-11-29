"""Tests for agent telemetry (agent_runs / agent_steps) and the LLM factory."""
import json
from decimal import Decimal

import pytest

from agent import client as client_module
from agent import config, llm, telemetry
from agent.client import AIAgentError, chat_completion
from tests.conftest import FakeConnection


class TelemetryConnection(FakeConnection):
    """FakeConnection that hides the per-connection SET timeouts."""

    def cursor(self):
        cursor = super().cursor()
        execute = cursor.execute

        def run(query, params=None):
            if query.lstrip().startswith("SET "):
                self.timeouts_set = True
                return
            execute(query, params)

        cursor.execute = run
        return cursor


@pytest.fixture
def telemetry_db(monkeypatch):
    """Enable telemetry and capture its SQL on one FakeConnection."""
    conn = TelemetryConnection()
    monkeypatch.setattr(telemetry.settings, "AI_TELEMETRY_ENABLED", True)
    monkeypatch.setattr(telemetry, "get_connection_db", lambda: conn)
    return conn


def _steps(conn):
    return [params for sql, params in conn.executed if sql.startswith("INSERT INTO agent_steps")]


def test_cost_uses_configured_prices(monkeypatch):
    monkeypatch.setattr(telemetry.settings, "AI_COST_INPUT_PER_1M_TOKENS", 2.5)
    monkeypatch.setattr(telemetry.settings, "AI_COST_OUTPUT_PER_1M_TOKENS", 10)
    assert telemetry.estimate_cost(1000, 500) == Decimal("0.007500")
    assert telemetry.estimate_cost(None, None) == Decimal("0")


def test_disabled_telemetry_touches_no_database(monkeypatch):
    def boom():
        raise AssertionError("database must not be used")

    monkeypatch.setattr(telemetry, "get_connection_db", boom)
    telemetry.record_step("llm", "x", "success")
    with telemetry.agent_run("extraction") as run_id:
        assert run_id is None


def test_database_errors_never_break_the_caller(monkeypatch):
    monkeypatch.setattr(telemetry.settings, "AI_TELEMETRY_ENABLED", True)

    def down():
        raise ConnectionError("db down")

    monkeypatch.setattr(telemetry, "get_connection_db", down)
    telemetry.record_step("llm", "x", "success")
    with telemetry.agent_run("extraction") as run_id:
        assert run_id is None


def test_run_groups_steps_and_rolls_up_totals(telemetry_db):
    telemetry_db.results = [(7,)]  # RETURNING run_id

    with telemetry.agent_run("extraction", invoice_id=42) as run_id:
        assert telemetry.current_run_id() == 7
        telemetry.record_step("tool", "verify_vendor", "success", latency_ms=5)

    assert run_id == 7
    assert telemetry.current_run_id() is None
    assert telemetry_db.timeouts_set  # telemetry never waits long on locks
    sql = [q for q, _ in telemetry_db.executed]
    assert sql[0].startswith("INSERT INTO agent_runs")
    assert telemetry_db.executed[0][1][:2] == (42, "extraction")
    assert _steps(telemetry_db)[0][0] == 7  # step attached to run 7
    update_sql, update_params = telemetry_db.executed[-1]
    assert update_sql.startswith("UPDATE agent_runs")
    assert update_params[0] == "success"


def test_failed_run_is_marked_and_error_propagates(telemetry_db):
    telemetry_db.results = [(3,)]
    with pytest.raises(ValueError):
        with telemetry.agent_run("review"):
            raise ValueError("bad model output")
    _, params = telemetry_db.executed[-1]
    assert params[0] == "failed"
    assert "bad model output" in params[2]


def _fake_http(monkeypatch, body):
    import io

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout):
        if isinstance(body, BaseException):
            raise body
        return Resp(json.dumps(body).encode())

    monkeypatch.setattr(client_module.urllib.request, "urlopen", fake_urlopen)


@pytest.fixture
def local_provider(monkeypatch):
    for name, value in {
        "AI_PROVIDER": "local", "AI_BASE_URL": "http://localhost:11434/v1",
        "AI_MODEL": "llama3.2:3b", "AI_API_KEY": "", "AI_API_VERSION": "",
        "AI_KEY_REQUIRED": False,
    }.items():
        monkeypatch.setattr(config, name, value)


def test_chat_completion_records_tokens(monkeypatch, telemetry_db, local_provider):
    _fake_http(monkeypatch, {
        "choices": [{"message": {"content": "hi"}}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30},
    })
    assert chat_completion([], step_name="extract_invoice") == "hi"

    (params,) = _steps(telemetry_db)
    # run_id, step_type, name, provider, model, status, latency, prompt, completion
    assert params[1:6] == ("llm", "extract_invoice", "local", "llama3.2:3b", "success")
    assert params[7:9] == (120, 30)


def test_chat_completion_records_failures(monkeypatch, telemetry_db, local_provider):
    import urllib.error

    _fake_http(monkeypatch, urllib.error.HTTPError("u", 429, "slow down", {}, None))
    with pytest.raises(AIAgentError):
        chat_completion([])
    (params,) = _steps(telemetry_db)
    assert params[5] == "rate_limited"


# ---------------------------------------------------------------- llm factory

def _set(monkeypatch, **values):
    for name, value in values.items():
        monkeypatch.setattr(config, name, value)


def test_factory_local(monkeypatch, local_provider):
    model = llm.get_chat_model()
    assert model.model_name == "llama3.2:3b"
    assert model.openai_api_base == "http://localhost:11434/v1"
    assert any(isinstance(cb, llm.TelemetryCallback) for cb in model.callbacks)


def test_factory_foundry_deployment_url_uses_azure_client(monkeypatch):
    from langchain_openai import AzureChatOpenAI

    _set(monkeypatch, AI_PROVIDER="foundry", AI_KEY_REQUIRED=True, AI_API_KEY="k",
         AI_BASE_URL="https://res.openai.azure.com/openai/deployments/gpt-4o",
         AI_MODEL="gpt-4o", AI_API_VERSION="2024-10-21")
    model = llm.get_chat_model()
    assert isinstance(model, AzureChatOpenAI)
    assert model.deployment_name == "gpt-4o"
    assert model.azure_endpoint == "https://res.openai.azure.com"


def test_factory_foundry_v1_url_uses_openai_client(monkeypatch):
    from langchain_openai import AzureChatOpenAI

    _set(monkeypatch, AI_PROVIDER="foundry", AI_KEY_REQUIRED=True, AI_API_KEY="k",
         AI_BASE_URL="https://res.openai.azure.com/openai/v1",
         AI_MODEL="my-deployment", AI_API_VERSION="")
    model = llm.get_chat_model()
    assert not isinstance(model, AzureChatOpenAI)
    assert model.default_headers["api-key"] == "k"


def test_factory_requires_key_for_hosted_providers(monkeypatch):
    _set(monkeypatch, AI_PROVIDER="openrouter", AI_KEY_REQUIRED=True, AI_API_KEY="",
         AI_BASE_URL="https://openrouter.ai/api/v1", AI_MODEL="m")
    with pytest.raises(ValueError, match="API key"):
        llm.get_chat_model()
