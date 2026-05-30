"""Unit tests for the consolidated handler.py Lambda function."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

import handler
from handler import (
    AthenaQueryFailedError,
    AthenaQueryTimeoutError,
    build_query,
    execute_athena_query,
    get_account_id,
    publish_metric,
    _extract_cost,
)


class TestBuildQuery:
    """Tests for build_query function."""

    def test_produces_correct_sql(self):
        sql = build_query("my_database", "my_table")
        expected = (
            "SELECT SUM(line_item_unblended_cost) "
            "FROM my_database.my_table "
            "WHERE bill_billing_period_start_date = date_trunc('month', current_date) "
            "AND line_item_line_item_type NOT IN ('Refund', 'Credits')"
        )
        assert sql == expected

    def test_includes_database_and_table(self):
        sql = build_query("cur_db", "cur_report")
        assert "cur_db.cur_report" in sql

    def test_excludes_refund_and_credits(self):
        sql = build_query("db", "tbl")
        assert "'Refund'" in sql
        assert "'Credits'" in sql
        assert "NOT IN" in sql


class TestExtractCost:
    """Tests for _extract_cost helper."""

    def test_extracts_numeric_value(self):
        mock_client = MagicMock()
        mock_client.get_query_results.return_value = {
            "ResultSet": {
                "Rows": [
                    {"Data": [{"VarCharValue": "sum"}]},
                    {"Data": [{"VarCharValue": "1234.56"}]},
                ]
            }
        }
        result = _extract_cost(mock_client, "query-123")
        assert result == 1234.56

    def test_returns_zero_for_null_value(self):
        mock_client = MagicMock()
        mock_client.get_query_results.return_value = {
            "ResultSet": {
                "Rows": [
                    {"Data": [{"VarCharValue": "sum"}]},
                    {"Data": [{}]},
                ]
            }
        }
        result = _extract_cost(mock_client, "query-123")
        assert result == 0.0

    def test_returns_zero_for_empty_string(self):
        mock_client = MagicMock()
        mock_client.get_query_results.return_value = {
            "ResultSet": {
                "Rows": [
                    {"Data": [{"VarCharValue": "sum"}]},
                    {"Data": [{"VarCharValue": ""}]},
                ]
            }
        }
        result = _extract_cost(mock_client, "query-123")
        assert result == 0.0

    def test_returns_zero_for_single_row(self):
        mock_client = MagicMock()
        mock_client.get_query_results.return_value = {
            "ResultSet": {
                "Rows": [
                    {"Data": [{"VarCharValue": "sum"}]},
                ]
            }
        }
        result = _extract_cost(mock_client, "query-123")
        assert result == 0.0

    def test_rounds_to_two_decimals(self):
        mock_client = MagicMock()
        mock_client.get_query_results.return_value = {
            "ResultSet": {
                "Rows": [
                    {"Data": [{"VarCharValue": "sum"}]},
                    {"Data": [{"VarCharValue": "99.999"}]},
                ]
            }
        }
        result = _extract_cost(mock_client, "query-123")
        assert result == 100.0


class TestGetAccountId:
    """Tests for get_account_id function."""

    def test_extracts_from_context_arn(self, mock_lambda_context):
        account_id = get_account_id(mock_lambda_context)
        assert account_id == "123456789012"

    @patch("handler.boto3.client")
    def test_falls_back_to_sts(self, mock_boto_client):
        mock_sts = MagicMock()
        mock_sts.get_caller_identity.return_value = {"Account": "987654321098"}
        mock_boto_client.return_value = mock_sts

        account_id = get_account_id(None)
        assert account_id == "987654321098"


class TestPublishMetric:
    """Tests for publish_metric function."""

    @patch("handler.boto3.client")
    def test_publishes_metric_successfully(self, mock_boto_client):
        mock_cw = MagicMock()
        mock_boto_client.return_value = mock_cw

        now = datetime(2024, 3, 15, 12, 0, 0, tzinfo=timezone.utc)
        publish_metric(100.50, "CUR/CostMetrics", "123456789012", now)

        mock_cw.put_metric_data.assert_called_once()
        call_kwargs = mock_cw.put_metric_data.call_args[1]
        assert call_kwargs["Namespace"] == "CUR/CostMetrics"
        metric = call_kwargs["MetricData"][0]
        assert metric["MetricName"] == "mtd_spend_unblended_gross"
        assert metric["Value"] == 100.50
        assert metric["Dimensions"] == [{"Name": "AccountId", "Value": "123456789012"}]

    @patch("handler.time.sleep")
    @patch("handler.boto3.client")
    def test_retries_on_transient_failure(self, mock_boto_client, mock_sleep):
        mock_cw = MagicMock()
        mock_boto_client.return_value = mock_cw
        mock_cw.put_metric_data.side_effect = [
            Exception("Transient error"),
            None,
        ]

        now = datetime(2024, 3, 15, 12, 0, 0, tzinfo=timezone.utc)
        publish_metric(50.0, "CUR/CostMetrics", "123456789012", now)

        assert mock_cw.put_metric_data.call_count == 2

    @patch("handler.time.sleep")
    @patch("handler.boto3.client")
    def test_raises_after_max_retries(self, mock_boto_client, mock_sleep):
        mock_cw = MagicMock()
        mock_boto_client.return_value = mock_cw
        mock_cw.put_metric_data.side_effect = Exception("Persistent error")

        now = datetime(2024, 3, 15, 12, 0, 0, tzinfo=timezone.utc)
        with pytest.raises(Exception, match="Persistent error"):
            publish_metric(50.0, "CUR/CostMetrics", "123456789012", now)

        assert mock_cw.put_metric_data.call_count == 3


class TestHandler:
    """Tests for the main handler function."""

    def test_raises_on_missing_env_vars(self, mock_lambda_context):
        with pytest.raises(ValueError, match="Missing required environment variables"):
            handler.handler({}, mock_lambda_context)

    @patch("handler.publish_metric")
    @patch("handler.execute_athena_query")
    def test_returns_success_on_happy_path(
        self, mock_execute, mock_publish, env_vars, mock_lambda_context
    ):
        mock_execute.return_value = 1234.56

        result = handler.handler({}, mock_lambda_context)

        assert result["status"] == "success"
        assert result["mtd_spend"] == 1234.56
        assert "1234.56" in result["message"]

    @patch("handler.execute_athena_query")
    def test_raises_athena_timeout(
        self, mock_execute, env_vars, mock_lambda_context
    ):
        mock_execute.side_effect = AthenaQueryTimeoutError("Timed out")

        with pytest.raises(AthenaQueryTimeoutError, match="Timed out"):
            handler.handler({}, mock_lambda_context)

    @patch("handler.execute_athena_query")
    def test_raises_athena_query_failed(
        self, mock_execute, env_vars, mock_lambda_context
    ):
        mock_execute.side_effect = AthenaQueryFailedError("Query FAILED: syntax error")

        with pytest.raises(AthenaQueryFailedError, match="syntax error"):
            handler.handler({}, mock_lambda_context)

    @patch("handler.publish_metric")
    @patch("handler.execute_athena_query")
    def test_raises_on_metric_publish_failure(
        self, mock_execute, mock_publish, env_vars, mock_lambda_context
    ):
        mock_execute.return_value = 500.0
        mock_publish.side_effect = Exception("CloudWatch unavailable")

        with pytest.raises(Exception, match="CloudWatch unavailable"):
            handler.handler({}, mock_lambda_context)
