# Implementation Plan: CUR Cost Spike Alerting

## Overview

Simplify the existing multi-module Lambda into a single `handler.py` file that executes one Athena query for month-to-date gross spend, publishes a CloudWatch metric, and triggers an alarm on threshold breach. Update the CloudFormation template to use S3-based Lambda code deployment with a single MTD alarm, and add a guided `deploy.sh` script for end-to-end deployment.

## Tasks

- [x] 1. Rewrite Lambda as single-file handler
  - [x] 1.1 Create new `handler.py` with consolidated logic
    - Implement `build_query(database, table)` that produces the MTD gross spend SQL: `SELECT SUM(line_item_unblended_cost) FROM {database}.{table} WHERE bill_billing_period_start_date = date_trunc('month', current_date) AND line_item_line_item_type NOT IN ('Refund', 'Credits')`
    - Implement `execute_athena_query(database, table, s3_output)` with polling (2s interval, 120s timeout), result extraction returning `0.0` for NULL/empty results
    - Implement `publish_metric(value, namespace, account_id, timestamp)` with exponential backoff retry (up to 3 attempts)
    - Implement `get_account_id(context)` extracting account from Lambda ARN with STS fallback
    - Implement `handler(event, context)` orchestrating the flow with structured error responses (`CONFIG_ERROR`, `ATHENA_TIMEOUT`, `ATHENA_QUERY_FAILED`, `METRIC_PUBLISH_FAILED`, `UNEXPECTED_ERROR`)
    - Define custom exceptions `AthenaQueryTimeoutError` and `AthenaQueryFailedError` inline
    - Only depend on `boto3` (available in Lambda runtime)
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 2.1, 2.2, 2.3, 2.4, 5.1, 5.3_

  - [ ]* 1.2 Write property test for query construction (Property 1)
    - **Property 1: Query construction produces correct SQL**
    - For any valid database/table name, `build_query` output contains `SUM(line_item_unblended_cost)`, references `{database}.{table}`, filters by `bill_billing_period_start_date = date_trunc('month', current_date)`, and excludes 'Refund' and 'Credits'
    - **Validates: Requirements 1.2**

  - [ ]* 1.3 Write property test for error response structure (Property 2)
    - **Property 2: Error responses are well-structured**
    - For any exception type, handler returns dict with keys `status` (equal to `"error"`), `error_type` (non-empty string), and `message` (non-empty string)
    - **Validates: Requirements 1.3, 2.4**

  - [ ]* 1.4 Write property test for NULL result handling (Property 5)
    - **Property 5: NULL query result yields zero spend**
    - For any Athena result that is NULL or empty, `_extract_cost` / `execute_athena_query` returns `0.0`
    - **Validates: Requirements 1.1, 2.1**

  - [ ]* 1.5 Write unit tests for handler
    - Test `build_query` produces exact expected SQL
    - Test handler returns `CONFIG_ERROR` when env vars are missing
    - Test handler returns success with correct `mtd_spend` on happy path (mock Athena + CloudWatch)
    - Test handler returns `ATHENA_TIMEOUT` when polling exceeds 120s
    - Test handler returns `ATHENA_QUERY_FAILED` on Athena failure
    - Test `publish_metric` retries on transient failure and raises on persistent failure
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 2.1, 2.4_

- [x] 2. Checkpoint - Verify single-file handler
  - Ensure all tests pass, ask the user if questions arise.

- [x] 3. Remove unused multi-module files
  - [x] 3.1 Delete superseded Lambda modules and update tests
    - Remove `lambda/athena_client.py`, `lambda/cost_calculator.py`, `lambda/date_range.py`, `lambda/metric_publisher.py`
    - Remove `lambda/__init__.py` (no longer needed for single-file)
    - Remove or rewrite `tests/test_cost_calculator.py` and `tests/test_date_range.py` to target the new `handler.py`
    - Update `tests/conftest.py` if it references removed modules
    - _Requirements: 8.1, 8.2_

- [x] 4. Update CloudFormation template
  - [x] 4.1 Modify `template.yaml` for single-metric architecture
    - Add `LambdaCodeS3Bucket` and `LambdaCodeS3Key` parameters
    - Replace inline `ZipFile` code with S3 reference (`S3Bucket` / `S3Key`)
    - Replace `DailyCostAlarm` and `MonthlyCostAlarm` with a single `MtdCostAlarm` evaluating `mtd_spend_unblended_gross`
    - Replace `DailyCostThreshold` and `MonthlyCostThreshold` parameters with a single `CostThreshold` parameter (default: 500)
    - Update alarm `Statistic` to `Maximum`, `Period` to 3600, `EvaluationPeriods` to 1
    - Update `ScheduleExpression` default to `rate(1 hour)`
    - Update `AlarmEvaluationPeriod` default to 3600
    - Remove `AlarmDatapointsToAlarm` parameter (fixed at 1)
    - Update Lambda handler reference to `handler.handler`
    - Update Outputs to reflect single alarm (`MtdCostAlarmArn`)
    - _Requirements: 3.1, 3.2, 4.1, 4.2, 4.3, 4.4, 5.2, 6.1, 6.2, 6.3, 9.1, 9.2, 9.3_

  - [ ]* 4.2 Write unit tests for CloudFormation template validation
    - Validate parameter defaults match design (schedule `rate(1 hour)`, period 3600, namespace `CUR/CostMetrics`, timeout 300, memory 256)
    - Validate `AllowedPattern` constraints on S3 and SNS ARN parameters
    - Validate IAM policy scoping (Glue, S3, CloudWatch namespace condition)
    - _Requirements: 6.1, 6.2, 6.3, 9.1, 9.2, 9.3_

- [x] 5. Create deployment script
  - [x] 5.1 Implement `deploy.sh` with guided deployment flow
    - Add prerequisite check (AWS CLI installed and configured via `aws sts get-caller-identity`)
    - Prompt for: Athena database, Athena table, S3 results location, cost threshold, notification email, S3 bucket for Lambda code, stack name
    - Display summary of collected values and ask for confirmation before proceeding
    - Package `handler.py` into `lambda.zip`
    - Upload `lambda.zip` to specified S3 bucket
    - Create SNS topic and subscribe the provided email address
    - Deploy CloudFormation stack with all parameters using `aws cloudformation deploy`
    - Use `set -euo pipefail` and explicit error messages on failure
    - Display success message with stack outputs on completion
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7_

  - [ ]* 5.2 Write property test for deployment script error handling (Property 4)
    - **Property 4: Deployment script exits non-zero on CLI failure**
    - For any AWS CLI command that returns non-zero, the script displays an error to stderr and exits non-zero
    - **Validates: Requirements 7.5**

- [x] 6. Checkpoint - Verify full integration
  - Ensure all tests pass, ask the user if questions arise.

- [x] 7. Wire everything together and final validation
  - [x] 7.1 Update `requirements.txt` and project documentation
    - Ensure `requirements.txt` only lists test dependencies (pytest, moto, hypothesis) since Lambda uses built-in boto3
    - Update or create a README section explaining the simplified architecture, deployment steps, and alarm behavior
    - _Requirements: 5.3_

  - [ ]* 7.2 Write integration tests for end-to-end Lambda flow
    - Test full handler execution with mocked Athena and CloudWatch (using moto or unittest.mock)
    - Verify metric data point structure: namespace, metric name `mtd_spend_unblended_gross`, `AccountId` dimension
    - Verify success response contains `mtd_spend` float
    - _Requirements: 1.1, 2.1, 2.2, 2.3_

- [x] 8. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional and can be skipped for faster MVP
- Each task references specific requirements for traceability
- Checkpoints ensure incremental validation
- Property tests validate universal correctness properties from the design document
- Unit tests validate specific examples and edge cases
- The language for implementation is Python (matching existing codebase and Lambda runtime)

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "1.3", "1.4", "1.5"] },
    { "id": 2, "tasks": ["3.1", "4.1"] },
    { "id": 3, "tasks": ["4.2", "5.1"] },
    { "id": 4, "tasks": ["5.2", "7.1"] },
    { "id": 5, "tasks": ["7.2"] }
  ]
}
```
