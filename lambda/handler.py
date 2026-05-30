"""Lambda handler for CUR Cost Spike Alerting.

Single-file implementation that executes an Athena query for month-to-date
gross spend, publishes the result as a CloudWatch custom metric, and returns
structured success/error responses.
"""

import logging
import os
import time
from datetime import datetime, timezone

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

POLL_INTERVAL_SECONDS = 2
QUERY_TIMEOUT_SECONDS = 120
MAX_PUBLISH_RETRIES = 3
EXCLUDED_LINE_ITEM_TYPES = ("Refund", "Credits")


class AthenaQueryTimeoutError(Exception):
    """Raised when an Athena query exceeds the polling timeout."""


class AthenaQueryFailedError(Exception):
    """Raised when an Athena query enters FAILED or CANCELLED state."""


def build_query(database: str, table: str) -> str:
    """Construct the CUR month-to-date gross spend SQL query.

    Args:
        database: Athena database name containing CUR data.
        table: Athena table name containing CUR data.

    Returns:
        SQL query string for computing gross spend.
    """
    return (
        f"SELECT SUM(line_item_unblended_cost) "
        f"FROM {database}.{table} "
        f"WHERE bill_billing_period_start_date = date_trunc('month', current_date) "
        f"AND line_item_line_item_type NOT IN ('Refund', 'Credits')"
    )


def _extract_cost(client, query_id: str) -> float:
    """Extract the scalar cost value from Athena query results.

    Args:
        client: Boto3 Athena client.
        query_id: Athena query execution ID.

    Returns:
        The gross spend value as a float, or 0.0 if NULL/empty.
    """
    result = client.get_query_results(QueryExecutionId=query_id)
    rows = result["ResultSet"]["Rows"]
    if len(rows) < 2:
        return 0.0
    value = rows[1]["Data"][0].get("VarCharValue")
    if value is None or value == "":
        return 0.0
    return round(float(value), 2)


def execute_athena_query(database: str, table: str, s3_output: str) -> float:
    """Execute the CUR query via Athena and return the gross spend value.

    Starts the query, polls for completion every 2 seconds up to 120 seconds,
    and extracts the scalar result.

    Args:
        database: Athena database name.
        table: Athena table name.
        s3_output: S3 path for Athena query results.

    Returns:
        Gross spend as a float (0.0 if no data).

    Raises:
        AthenaQueryTimeoutError: If polling exceeds 120 seconds.
        AthenaQueryFailedError: If the query enters FAILED or CANCELLED state.
    """
    client = boto3.client("athena")
    sql = build_query(database, table)

    # Build query execution params. If the workgroup uses managed query results,
    # setting ResultConfiguration will cause a conflict — try without it on retry.
    start_params = {"QueryString": sql}
    if s3_output:
        start_params["ResultConfiguration"] = {"OutputLocation": s3_output}

    try:
        response = client.start_query_execution(**start_params)
    except client.exceptions.InvalidRequestException as exc:
        if "ManagedQueryResultsConfiguration" in str(exc):
            # Workgroup manages results location; omit ResultConfiguration
            start_params.pop("ResultConfiguration", None)
            response = client.start_query_execution(**start_params)
        else:
            raise
    query_id = response["QueryExecutionId"]

    elapsed = 0
    while elapsed < QUERY_TIMEOUT_SECONDS:
        execution = client.get_query_execution(QueryExecutionId=query_id)
        state = execution["QueryExecution"]["Status"]["State"]

        if state == "SUCCEEDED":
            return _extract_cost(client, query_id)
        if state in ("FAILED", "CANCELLED"):
            reason = execution["QueryExecution"]["Status"].get(
                "StateChangeReason", "Unknown"
            )
            raise AthenaQueryFailedError(
                f"Query {query_id} {state}: {reason}"
            )

        time.sleep(POLL_INTERVAL_SECONDS)
        elapsed += POLL_INTERVAL_SECONDS

    raise AthenaQueryTimeoutError(
        f"Query {query_id} timed out after {QUERY_TIMEOUT_SECONDS}s"
    )


def publish_metric(
    value: float, namespace: str, account_id: str, timestamp: datetime
) -> None:
    """Publish mtd_spend_unblended_gross metric to CloudWatch with retries.

    Uses exponential backoff (2^attempt seconds) for up to 3 attempts.

    Args:
        value: The gross spend value to publish.
        namespace: CloudWatch metric namespace.
        account_id: AWS account ID for the AccountId dimension.
        timestamp: Timestamp for the metric data point.

    Raises:
        Exception: Re-raises the last exception after all retries are exhausted.
    """
    client = boto3.client("cloudwatch")
    metric_data = [
        {
            "MetricName": "mtd_spend_unblended_gross",
            "Dimensions": [{"Name": "AccountId", "Value": account_id}],
            "Timestamp": timestamp,
            "Value": value,
            "Unit": "None",
        }
    ]

    for attempt in range(MAX_PUBLISH_RETRIES):
        try:
            client.put_metric_data(Namespace=namespace, MetricData=metric_data)
            return
        except Exception as exc:
            if attempt == MAX_PUBLISH_RETRIES - 1:
                raise
            time.sleep(2**attempt)


def get_account_id(context) -> str:
    """Extract AWS account ID from Lambda context ARN or STS fallback.

    Parses the account ID from the invoked function ARN
    (format: arn:aws:lambda:region:account-id:function:name).
    Falls back to STS get_caller_identity if context is unavailable.

    Args:
        context: Lambda context object (may be None in tests).

    Returns:
        AWS account ID string.
    """
    if context and hasattr(context, "invoked_function_arn"):
        parts = context.invoked_function_arn.split(":")
        if len(parts) >= 5:
            return parts[4]
    return boto3.client("sts").get_caller_identity()["Account"]


def handler(event: dict, context) -> dict:
    """Lambda entry point - query CUR, publish metric, return result.

    Orchestrates the full flow: validates configuration, executes the Athena
    query, publishes the metric, and returns a structured response.

    Args:
        event: Lambda event payload (unused).
        context: Lambda context object providing runtime information.

    Returns:
        dict with status and mtd_spend on success.

    Raises:
        ValueError: If required environment variables are missing.
        AthenaQueryTimeoutError: If the Athena query times out.
        AthenaQueryFailedError: If the Athena query fails.
        Exception: Any other error (metric publish failure, etc.)
    """
    database = os.environ.get("ATHENA_DATABASE")
    table = os.environ.get("ATHENA_TABLE")
    s3_output = os.environ.get("S3_QUERY_RESULTS_LOCATION")
    namespace = os.environ.get("METRIC_NAMESPACE", "CUR/CostMetrics")

    # Validate configuration
    missing = [
        v
        for v, val in [
            ("ATHENA_DATABASE", database),
            ("ATHENA_TABLE", table),
            ("S3_QUERY_RESULTS_LOCATION", s3_output),
        ]
        if not val
    ]
    if missing:
        raise ValueError(f"Missing required environment variables: {missing}")

    now = datetime.now(timezone.utc)
    spend = execute_athena_query(database, table, s3_output)
    account_id = get_account_id(context)
    publish_metric(spend, namespace, account_id, now)

    logger.info(
        "Published mtd_spend_unblended_gross=%.2f to namespace %s",
        spend,
        namespace,
    )
    return {
        "status": "success",
        "mtd_spend": spend,
        "message": (
            f"Published mtd_spend_unblended_gross={spend:.2f} "
            f"to namespace {namespace}"
        ),
    }
