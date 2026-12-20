"""Reuse the benchmark application's embedded-database fixtures."""

import pytest

from benchmark_test.conftest import (  # noqa: F401
    bench,
    pytest_generate_tests,
    recorder,
    world_app,
)
from evaluation_test.framework.config import EvalSettings
from evaluation_test.framework.llm import LangChainChat


@pytest.fixture(scope="session")
def eval_settings() -> EvalSettings:
    return EvalSettings()


@pytest.fixture
def external_chat(eval_settings: EvalSettings):
    if not eval_settings.live:
        pytest.skip("model-driven external suite: set BENCH_LIVE=1")
    return LangChainChat(
        url=eval_settings.llm_url,
        model=eval_settings.llm_model,
        api_key=eval_settings.llm_api_key,
        temperature=eval_settings.llm_temperature,
        max_tokens=eval_settings.llm_max_tokens,
        timeout=eval_settings.llm_timeout,
        thinking=eval_settings.llm_thinking,
    )
