"""Shared test fixtures for CUR Cost Spike Alerting tests."""

import sys
from pathlib import Path

import pytest

# Add the lambda directory to sys.path so handler.py can be imported directly
_lambda_dir = Path(__file__).resolve().parent.parent / "lambda"
sys.path.insert(0, str(_lambda_dir))


@pytest.fixture
def env_vars(monkeypatch):
    """Set required environment variables for Lambda configuration."""
    monkeypatch.setenv("ATHENA_DATABASE", "test_cur_db")
    monkeypatch.setenv("ATHENA_TABLE", "test_cur_table")
    monkeypatch.setenv("S3_QUERY_RESULTS_LOCATION", "s3://test-bucket/query-results/")
    monkeypatch.setenv("METRIC_NAMESPACE", "CUR/CostMetrics")


@pytest.fixture
def mock_lambda_context():
    """Create a mock Lambda context object with a valid ARN."""

    class MockContext:
        invoked_function_arn = (
            "arn:aws:lambda:us-east-1:123456789012:function:CostSpikeLambda"
        )
        function_name = "CostSpikeLambda"
        memory_limit_in_mb = 256
        aws_request_id = "test-request-id"

    return MockContext()
