# Requirements Document

## Introduction

This feature simplifies the existing CUR Cost Spike Alerting application into a single-purpose tool: a Lambda function that runs a single Athena query on a configurable schedule to retrieve month-to-date gross AWS spend, publishes the result as a CloudWatch custom metric, and triggers a CloudWatch Alarm when spend exceeds a deployment-configured threshold. The solution includes a CloudFormation template for infrastructure and a beginner-friendly bash deployment script that handles packaging, S3 upload, SNS topic creation, email subscription, and stack deployment.

## Glossary

- **Lambda_Function**: The AWS Lambda function (single `handler.py` file) that executes the CUR query and publishes the metric.
- **CUR_Query**: The Athena SQL query that computes month-to-date gross spend from the Cost and Usage Report data.
- **CloudWatch_Metric**: The custom CloudWatch metric representing current billing period gross spend.
- **Cost_Alarm**: The single CloudWatch Alarm that evaluates the custom metric against a configured threshold.
- **Deployment_Script**: The bash script (`deploy.sh`) that interactively guides a user through packaging, uploading, and deploying the solution.
- **CloudFormation_Template**: The infrastructure-as-code template (`template.yaml`) defining all AWS resources.
- **SNS_Topic**: The Simple Notification Service topic used to deliver alarm notifications via email.
- **Billing_Period**: The current calendar month from the 1st at 00:00 UTC to the current date.
- **Gross_Spend**: The SUM of `line_item_unblended_cost` excluding line items of type 'Refund' or 'Credits'.

## Requirements

### Requirement 1: CUR Query Execution

**User Story:** As an AWS account owner, I want the system to query my CUR data for month-to-date gross spend, so that I have an up-to-date view of my billing period costs.

#### Acceptance Criteria

1. WHEN the Lambda_Function is invoked, THE Lambda_Function SHALL execute the CUR_Query against the configured Athena database and table.
2. THE CUR_Query SHALL compute Gross_Spend using the SQL statement: `SELECT SUM(line_item_unblended_cost) FROM {database}.{table} WHERE bill_billing_period_start_date = date_trunc('month', current_date) AND line_item_line_item_type NOT IN ('Refund', 'Credits')`.
3. IF the Athena query fails or times out, THEN THE Lambda_Function SHALL return a structured error response containing the error type and message.
4. THE Lambda_Function SHALL retrieve the Athena database name, table name, and S3 query results location from environment variables.

### Requirement 2: CloudWatch Metric Publishing

**User Story:** As an AWS account owner, I want the gross spend value published as a CloudWatch metric, so that I can monitor spend trends and trigger alarms.

#### Acceptance Criteria

1. WHEN the CUR_Query returns a result, THE Lambda_Function SHALL publish the Gross_Spend value as a single CloudWatch_Metric.
2. THE CloudWatch_Metric SHALL use a configurable namespace (default: `CUR/CostMetrics`) and a metric name of `mtd_spend_unblended_gross`.
3. THE CloudWatch_Metric SHALL include an `AccountId` dimension set to the AWS account ID of the Lambda execution environment.
4. IF publishing the CloudWatch_Metric fails after retry attempts, THEN THE Lambda_Function SHALL return a structured error response indicating metric publish failure.

### Requirement 3: Scheduled Execution

**User Story:** As an AWS account owner, I want the cost query to run automatically on a recurring schedule, so that my spend metric stays current without manual intervention.

#### Acceptance Criteria

1. THE CloudFormation_Template SHALL configure an EventBridge rule to invoke the Lambda_Function on a recurring schedule.
2. THE CloudFormation_Template SHALL accept a schedule interval parameter with a default value of 1 hour expressed as `rate(1 hour)`.
3. WHEN the EventBridge rule triggers, THE Lambda_Function SHALL execute within the configured timeout period.

### Requirement 4: Cost Threshold Alarm

**User Story:** As an AWS account owner, I want to receive an alert when my month-to-date spend exceeds a threshold, so that I can take action before costs spiral.

#### Acceptance Criteria

1. THE CloudFormation_Template SHALL define a single Cost_Alarm that evaluates the `mtd_spend_unblended_gross` metric.
2. THE Cost_Alarm SHALL trigger when the metric value exceeds a threshold specified as a CloudFormation parameter during deployment.
3. THE Cost_Alarm SHALL evaluate data points with a configurable period (default: 1 hour).
4. WHEN the Cost_Alarm transitions to ALARM state, THE Cost_Alarm SHALL send a notification to the configured SNS_Topic.

### Requirement 5: Single-File Lambda Implementation

**User Story:** As a developer, I want all Lambda logic in a single `handler.py` file, so that the codebase is simple to understand and maintain.

#### Acceptance Criteria

1. THE Lambda_Function SHALL contain all query execution, metric publishing, and error handling logic in a single `handler.py` file.
2. THE CloudFormation_Template SHALL deploy the Lambda_Function code from an S3 bucket (not inline ZipFile).
3. THE Lambda_Function SHALL depend only on the `boto3` library available in the Lambda runtime (no additional dependencies).

### Requirement 6: CloudFormation Template Parameters

**User Story:** As a deployer, I want all configurable values exposed as CloudFormation parameters, so that I can customize the deployment without modifying code.

#### Acceptance Criteria

1. THE CloudFormation_Template SHALL accept parameters for: Athena database name, Athena table name, S3 query results location, cost threshold (USD), schedule interval, alarm evaluation period, metric namespace, Lambda timeout, Lambda memory size, and the S3 bucket and key for the Lambda code package.
2. THE CloudFormation_Template SHALL define sensible default values for: schedule interval (`rate(1 hour)`), alarm evaluation period (3600 seconds), metric namespace (`CUR/CostMetrics`), Lambda timeout (300 seconds), and Lambda memory size (256 MB).
3. THE CloudFormation_Template SHALL validate parameter inputs using AllowedPattern or MinValue/MaxValue constraints where applicable.

### Requirement 7: Deployment Script

**User Story:** As someone new to AWS, I want a guided deployment script that handles all setup steps, so that I can deploy the solution without deep AWS expertise.

#### Acceptance Criteria

1. THE Deployment_Script SHALL interactively prompt the user for all required configuration values (Athena database, table, S3 results location, cost threshold, notification email, S3 bucket for Lambda code, and stack name).
2. THE Deployment_Script SHALL package the `handler.py` file into a zip archive and upload it to the specified S3 bucket.
3. THE Deployment_Script SHALL create an SNS_Topic and subscribe the provided email address to it.
4. THE Deployment_Script SHALL deploy the CloudFormation_Template using the AWS CLI with the collected parameter values.
5. IF any AWS CLI command fails, THEN THE Deployment_Script SHALL display a clear error message and exit with a non-zero status code.
6. THE Deployment_Script SHALL validate that the AWS CLI is installed and configured before proceeding with deployment steps.
7. THE Deployment_Script SHALL display a summary of all collected values and ask for confirmation before executing deployment actions.

### Requirement 8: Removal of Unused Modules

**User Story:** As a developer, I want unused multi-file modules removed, so that the codebase reflects the simplified single-file architecture.

#### Acceptance Criteria

1. THE project SHALL remove the following files that are superseded by the single-file implementation: `cost_calculator.py`, `date_range.py`, `athena_client.py`, and `metric_publisher.py`.
2. THE project SHALL remove or update test files that reference the removed modules.

### Requirement 9: IAM Permissions

**User Story:** As a security-conscious deployer, I want the Lambda function to have least-privilege permissions, so that the blast radius of any compromise is minimized.

#### Acceptance Criteria

1. THE CloudFormation_Template SHALL create an IAM role granting the Lambda_Function permissions for: Athena query execution, S3 read/write to the query results location, CloudWatch PutMetricData scoped to the configured namespace, Glue catalog access for the configured database and table, and CloudWatch Logs for function logging.
2. THE CloudFormation_Template SHALL scope S3 permissions to the specific query results bucket and prefix.
3. THE CloudFormation_Template SHALL scope Glue permissions to the specific database and table resources.
