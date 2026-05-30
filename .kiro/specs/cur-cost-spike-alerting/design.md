# Design Document

## Overview

This design simplifies the CUR Cost Spike Alerting application from a multi-module Lambda into a single `handler.py` file that:

1. Executes a single Athena query to compute month-to-date gross spend (excluding Refunds and Credits)
2. Publishes the result as a CloudWatch custom metric (`mtd_spend_unblended_gross`)
3. Triggers a CloudWatch Alarm when spend exceeds a configured threshold

The solution is deployed via a CloudFormation template and a guided bash deployment script (`deploy.sh`) that handles packaging, S3 upload, SNS topic creation, and stack deployment.

## Architecture

```
┌──────────────┐        ┌──────────────────┐        ┌─────────────┐
│ EventBridge  │──────▶ │  Lambda Function │──────▶ │   Athena    │
│ (scheduled)  │        │  (handler.py)    │        │  (CUR data) │
└──────────────┘        └────────┬─────────┘        └─────────────┘
                                 │
                                 ▼
                        ┌──────────────────┐        ┌─────────────┐
                        │   CloudWatch     │──────▶ │  SNS Topic  │
                        │   Custom Metric  │        │  (email)    │
                        │   + Alarm        │        └─────────────┘
                        └──────────────────┘
```

**Flow:**
1. EventBridge invokes Lambda on a configurable schedule (default: `rate(1 hour)`)
2. Lambda runs a single Athena SQL query against the CUR table
3. Lambda publishes the result as a CloudWatch metric with `AccountId` dimension
4. CloudWatch Alarm evaluates the metric against the configured threshold
5. If threshold is breached, alarm sends notification to SNS topic (email subscriber)

## Components and Interfaces

### 1. Lambda Function (`handler.py`)

A single Python file containing all logic: query construction, Athena execution with polling, cost computation, metric publishing with retries, and structured error handling.

```python
# handler.py - Single-file Lambda implementation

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


def build_query(database: str, table: str) -> str:
    """Construct the CUR month-to-date gross spend SQL query."""
    ...


def execute_athena_query(database: str, table: str, s3_output: str) -> float:
    """Execute the CUR query via Athena and return the gross spend value."""
    ...


def publish_metric(value: float, namespace: str, account_id: str, timestamp: datetime) -> None:
    """Publish mtd_spend_unblended_gross metric to CloudWatch with retries."""
    ...


def get_account_id(context) -> str:
    """Extract AWS account ID from Lambda context ARN or STS fallback."""
    ...


def handler(event: dict, context) -> dict:
    """Lambda entry point - query CUR, publish metric, return result."""
    ...
```

### 2. CloudFormation Template (`template.yaml`)

Defines all infrastructure resources with configurable parameters.

### 3. Deployment Script (`deploy.sh`)

Interactive bash script guiding users through the full deployment process.

### Lambda Handler Interface

**Input:** EventBridge scheduled event (payload ignored)

**Output (success):**
```python
{
    "status": "success",
    "mtd_spend": 1234.56,
    "message": "Published mtd_spend_unblended_gross=1234.56 to namespace CUR/CostMetrics"
}
```

**Output (error):**
```python
{
    "status": "error",
    "error_type": "CONFIG_ERROR" | "ATHENA_TIMEOUT" | "ATHENA_QUERY_FAILED" | "METRIC_PUBLISH_FAILED" | "UNEXPECTED_ERROR",
    "message": "Human-readable error description"
}
```

### Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `ATHENA_DATABASE` | Yes | — | Athena database containing CUR data |
| `ATHENA_TABLE` | Yes | — | Athena table containing CUR data |
| `S3_QUERY_RESULTS_LOCATION` | Yes | — | S3 path for Athena query results |
| `METRIC_NAMESPACE` | No | `CUR/CostMetrics` | CloudWatch metric namespace |

### CloudFormation Parameters

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `AthenaDatabase` | String | — | Athena database name |
| `AthenaTable` | String | — | Athena table name |
| `S3QueryResultsLocation` | String | — | S3 location for query results |
| `CostThreshold` | Number | 500 | USD threshold for alarm |
| `ScheduleExpression` | String | `rate(1 hour)` | EventBridge schedule |
| `AlarmEvaluationPeriod` | Number | 3600 | Alarm period in seconds |
| `MetricNamespace` | String | `CUR/CostMetrics` | CloudWatch namespace |
| `LambdaTimeout` | Number | 300 | Lambda timeout (seconds) |
| `LambdaMemorySize` | Number | 256 | Lambda memory (MB) |
| `LambdaCodeS3Bucket` | String | — | S3 bucket for Lambda zip |
| `LambdaCodeS3Key` | String | — | S3 key for Lambda zip |
| `SnsTopicArn` | String | — | SNS topic ARN for notifications |

### Deployment Script Interface

The script prompts for:
1. Athena database name
2. Athena table name
3. S3 query results location
4. Cost threshold (USD)
5. Notification email address
6. S3 bucket for Lambda code
7. CloudFormation stack name

## Data Models

### Athena Query Result

The CUR query returns a single scalar value:

```sql
SELECT SUM(line_item_unblended_cost)
FROM {database}.{table}
WHERE bill_billing_period_start_date = date_trunc('month', current_date)
  AND line_item_line_item_type NOT IN ('Refund', 'Credits')
```

**Result:** A single row with one column containing the numeric gross spend value (or NULL if no data).

### CloudWatch Metric Data Point

```python
{
    "MetricName": "mtd_spend_unblended_gross",
    "Dimensions": [{"Name": "AccountId", "Value": "<account-id>"}],
    "Timestamp": "<invocation-time>",
    "Value": <gross_spend_float>,
    "Unit": "None"
}
```

### CloudWatch Alarm Configuration

```python
{
    "MetricName": "mtd_spend_unblended_gross",
    "Namespace": "<configured-namespace>",
    "Statistic": "Maximum",
    "Period": 3600,  # configurable
    "EvaluationPeriods": 1,
    "Threshold": <configured-threshold>,
    "ComparisonOperator": "GreaterThanThreshold",
    "TreatMissingData": "missing",
    "Dimensions": [{"Name": "AccountId", "Value": "<account-id>"}]
}
```

## Detailed Component Design

### `build_query(database, table) -> str`

Constructs the exact SQL string specified in the requirements. Uses f-string interpolation for database and table names (these come from trusted environment variables, not user input).

```python
def build_query(database: str, table: str) -> str:
    return (
        f"SELECT SUM(line_item_unblended_cost) "
        f"FROM {database}.{table} "
        f"WHERE bill_billing_period_start_date = date_trunc('month', current_date) "
        f"AND line_item_line_item_type NOT IN ('Refund', 'Credits')"
    )
```

### `execute_athena_query(database, table, s3_output) -> float`

1. Calls `build_query()` to get the SQL
2. Starts Athena query execution via `start_query_execution`
3. Polls `get_query_execution` every 2 seconds until SUCCEEDED, FAILED, or timeout (120s)
4. On success, fetches results via `get_query_results` and extracts the scalar value
5. Returns `0.0` if the result is NULL (no CUR data for the period)
6. Raises `AthenaQueryTimeoutError` or `AthenaQueryFailedError` on failure

```python
def execute_athena_query(database: str, table: str, s3_output: str) -> float:
    client = boto3.client("athena")
    sql = build_query(database, table)

    response = client.start_query_execution(
        QueryString=sql,
        ResultConfiguration={"OutputLocation": s3_output},
    )
    query_id = response["QueryExecutionId"]

    elapsed = 0
    while elapsed < QUERY_TIMEOUT_SECONDS:
        execution = client.get_query_execution(QueryExecutionId=query_id)
        state = execution["QueryExecution"]["Status"]["State"]

        if state == "SUCCEEDED":
            return _extract_cost(client, query_id)
        if state in ("FAILED", "CANCELLED"):
            reason = execution["QueryExecution"]["Status"].get("StateChangeReason", "Unknown")
            raise AthenaQueryFailedError(f"Query {query_id} {state}: {reason}")

        time.sleep(POLL_INTERVAL_SECONDS)
        elapsed += POLL_INTERVAL_SECONDS

    raise AthenaQueryTimeoutError(f"Query {query_id} timed out after {QUERY_TIMEOUT_SECONDS}s")


def _extract_cost(client, query_id: str) -> float:
    result = client.get_query_results(QueryExecutionId=query_id)
    rows = result["ResultSet"]["Rows"]
    if len(rows) < 2:
        return 0.0
    value = rows[1]["Data"][0].get("VarCharValue")
    if value is None or value == "":
        return 0.0
    return round(float(value), 2)
```

### `publish_metric(value, namespace, account_id, timestamp) -> None`

Publishes a single metric data point with exponential backoff retry (up to 3 attempts).

```python
def publish_metric(value: float, namespace: str, account_id: str, timestamp: datetime) -> None:
    client = boto3.client("cloudwatch")
    metric_data = [{
        "MetricName": "mtd_spend_unblended_gross",
        "Dimensions": [{"Name": "AccountId", "Value": account_id}],
        "Timestamp": timestamp,
        "Value": value,
        "Unit": "None",
    }]

    for attempt in range(MAX_PUBLISH_RETRIES):
        try:
            client.put_metric_data(Namespace=namespace, MetricData=metric_data)
            return
        except Exception as exc:
            if attempt == MAX_PUBLISH_RETRIES - 1:
                raise
            time.sleep(2 ** attempt)
```

### `get_account_id(context) -> str`

Extracts account ID from the Lambda context ARN (format: `arn:aws:lambda:region:account-id:function:name`). Falls back to STS `get_caller_identity` if context is unavailable.

```python
def get_account_id(context) -> str:
    if context and hasattr(context, "invoked_function_arn"):
        parts = context.invoked_function_arn.split(":")
        if len(parts) >= 5:
            return parts[4]
    return boto3.client("sts").get_caller_identity()["Account"]
```

### `handler(event, context) -> dict`

Orchestrates the full flow with structured error handling:

```python
def handler(event: dict, context) -> dict:
    database = os.environ.get("ATHENA_DATABASE")
    table = os.environ.get("ATHENA_TABLE")
    s3_output = os.environ.get("S3_QUERY_RESULTS_LOCATION")
    namespace = os.environ.get("METRIC_NAMESPACE", "CUR/CostMetrics")

    # Validate configuration
    missing = [v for v, val in [("ATHENA_DATABASE", database), ("ATHENA_TABLE", table),
               ("S3_QUERY_RESULTS_LOCATION", s3_output)] if not val]
    if missing:
        return {"status": "error", "error_type": "CONFIG_ERROR", "message": f"Missing: {missing}"}

    try:
        now = datetime.now(timezone.utc)
        spend = execute_athena_query(database, table, s3_output)
        account_id = get_account_id(context)
        publish_metric(spend, namespace, account_id, now)
        return {
            "status": "success",
            "mtd_spend": spend,
            "message": f"Published mtd_spend_unblended_gross={spend:.2f} to namespace {namespace}",
        }
    except AthenaQueryTimeoutError as exc:
        return {"status": "error", "error_type": "ATHENA_TIMEOUT", "message": str(exc)}
    except AthenaQueryFailedError as exc:
        return {"status": "error", "error_type": "ATHENA_QUERY_FAILED", "message": str(exc)}
    except Exception as exc:
        logger.error("Unexpected error: %s", exc, exc_info=True)
        return {"status": "error", "error_type": "UNEXPECTED_ERROR", "message": str(exc)}
```

## Deployment Script Design (`deploy.sh`)

```bash
#!/usr/bin/env bash
set -euo pipefail

# 1. Validate prerequisites (aws CLI installed and configured)
# 2. Prompt for all configuration values
# 3. Display summary and ask for confirmation
# 4. Package handler.py into lambda.zip
# 5. Upload lambda.zip to S3
# 6. Create SNS topic and subscribe email
# 7. Deploy CloudFormation stack with parameters
# 8. Display success message with stack outputs
```

**Error handling:** Each AWS CLI command is checked via `set -e` and explicit error messages before exit.

**Prerequisite check:**
```bash
if ! command -v aws &> /dev/null; then
    echo "ERROR: AWS CLI is not installed." >&2
    exit 1
fi
if ! aws sts get-caller-identity &> /dev/null; then
    echo "ERROR: AWS CLI is not configured." >&2
    exit 1
fi
```

## CloudFormation Template Changes

The template will be updated to:

1. **Remove** the inline `ZipFile` code from the Lambda resource
2. **Add** `LambdaCodeS3Bucket` and `LambdaCodeS3Key` parameters
3. **Replace** the `Code` property with S3 reference:
   ```yaml
   Code:
     S3Bucket: !Ref LambdaCodeS3Bucket
     S3Key: !Ref LambdaCodeS3Key
   ```
4. **Simplify** to a single alarm (`MtdCostAlarm`) evaluating `mtd_spend_unblended_gross`
5. **Remove** the daily alarm (no longer needed with single MTD query)
6. **Update** schedule default to `rate(1 hour)`
7. **Update** alarm period default to 3600 seconds

## Error Handling

| Error Condition | Error Type | Behavior |
|----------------|------------|----------|
| Missing env vars | `CONFIG_ERROR` | Return immediately, no AWS calls |
| Athena query timeout (>120s) | `ATHENA_TIMEOUT` | Return after polling exhausted |
| Athena query FAILED/CANCELLED | `ATHENA_QUERY_FAILED` | Return with Athena error reason |
| CloudWatch publish fails (3 retries) | `METRIC_PUBLISH_FAILED` | Raise after retries exhausted |
| Any other exception | `UNEXPECTED_ERROR` | Log full traceback, return error |

All error responses follow the same structure: `{"status": "error", "error_type": "...", "message": "..."}`.

## Testing Strategy

**Unit Tests (example-based):**
- Verify `build_query` produces the exact expected SQL for known inputs
- Verify handler returns `CONFIG_ERROR` when environment variables are missing
- Verify metric data point structure (namespace, metric name, dimensions)
- Verify CloudFormation template parameter defaults and constraints

**Property Tests (randomized):**
- Query construction correctness across arbitrary database/table names
- Error response structure consistency across all failure modes
- Retry behavior under transient and persistent failures
- NULL/empty result handling

**Integration Tests:**
- End-to-end Lambda execution with mocked Athena and CloudWatch
- Deployment script execution against localstack or dry-run mode

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Query construction produces correct SQL

*For any* valid Athena database name and table name, the `build_query` function SHALL produce a SQL string that contains `SUM(line_item_unblended_cost)`, references `{database}.{table}`, filters by `bill_billing_period_start_date = date_trunc('month', current_date)`, and excludes line item types 'Refund' and 'Credits'.

**Validates: Requirements 1.2**

### Property 2: Error responses are well-structured

*For any* exception raised during Lambda execution (Athena timeout, Athena failure, CloudWatch publish failure, or unexpected error), the handler SHALL return a dict containing exactly the keys `status` (equal to `"error"`), `error_type` (a non-empty string), and `message` (a non-empty string).

**Validates: Requirements 1.3, 2.4**

### Property 3: Metric publish retries with backoff

*For any* transient CloudWatch `put_metric_data` failure that resolves within 3 attempts, the `publish_metric` function SHALL eventually succeed without raising an exception. *For any* persistent failure across all 3 attempts, the function SHALL raise the last exception.

**Validates: Requirements 2.4**

### Property 4: Deployment script exits non-zero on CLI failure

*For any* AWS CLI command executed by the deployment script that returns a non-zero exit code, the script SHALL display an error message to stderr and exit with a non-zero status code.

**Validates: Requirements 7.5**

### Property 5: NULL query result yields zero spend

*For any* Athena query execution that returns NULL or an empty result set (no CUR data for the billing period), the `execute_athena_query` function SHALL return `0.0` rather than raising an error.

**Validates: Requirements 1.1, 2.1**
