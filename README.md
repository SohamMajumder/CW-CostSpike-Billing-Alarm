# CUR Cost Spike Alerting

Automated AWS cost spike detection using a single Lambda function that queries your Cost and Usage Report (CUR) data via Athena, publishes a CloudWatch custom metric for month-to-date spend, and triggers an alarm when spend exceeds a configurable threshold.

## How It Works

1. An EventBridge rule invokes a Lambda function on a schedule (default: every hour)
2. The Lambda executes a single Athena query against your CUR table to compute **month-to-date gross spend** (excluding Refunds and Credits)
3. The result is published as a CloudWatch custom metric (`mtd_spend_unblended_gross`) with an `AccountId` dimension
4. A CloudWatch Alarm evaluates the metric and sends an SNS email notification when spend exceeds your configured threshold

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

The Lambda is a single file (`lambda/handler.py`) with no external dependencies beyond `boto3` (provided by the Lambda runtime).

## Prerequisites

Before deploying, ensure you have:

1. **AWS CLI** installed and configured with credentials that have permissions to create CloudFormation stacks, IAM roles, Lambda functions, and EventBridge rules
2. **CUR data in Athena** — You need an existing Athena database and table populated with AWS Cost and Usage Report data. See [AWS docs on setting up CUR with Athena](https://docs.aws.amazon.com/cur/latest/userguide/cur-query-athena.html).
3. **Two S3 buckets** (can be the same bucket with different prefixes):
   - One for Athena query results (the Lambda writes query output here)
   - One for uploading the Lambda deployment package (zip file)
4. **`zip` utility** installed (standard on macOS and most Linux distributions)
5. **Python 3.8+** (only needed for running tests locally)

## Deployment

### Option 1: Guided Script (Recommended)

The interactive deployment script handles everything:

```bash
chmod +x deploy.sh
./deploy.sh
```

The script will:

1. ✅ Verify AWS CLI is installed and credentials are valid
2. 📝 Prompt you for all configuration values:
   - Athena database name
   - Athena table name
   - S3 location for Athena query results (e.g. `s3://my-bucket/athena-results/`)
   - Cost threshold in USD (default: 500)
   - Notification email address
   - S3 bucket for Lambda code upload
   - CloudFormation stack name (default: `cur-cost-spike-alerting`)
3. 📋 Display a summary and ask for confirmation
4. 📦 Package `handler.py` into `lambda.zip`
5. ☁️ Upload `lambda.zip` to your S3 bucket
6. 📧 Create an SNS topic and subscribe your email
7. 🚀 Deploy the CloudFormation stack

**After deployment:** Check your email and confirm the SNS subscription. You won't receive alarm notifications until the subscription is confirmed.

### Option 2: Manual Deployment

If you prefer to deploy manually:

```bash
# 1. Package the Lambda function
cd lambda && zip -q ../lambda.zip handler.py && cd ..

# 2. Upload to S3
aws s3 cp lambda.zip s3://YOUR-CODE-BUCKET/lambda.zip

# 3. Create SNS topic
SNS_ARN=$(aws sns create-topic --name cost-spike-notifications --query 'TopicArn' --output text)

# 4. Subscribe your email
aws sns subscribe --topic-arn "$SNS_ARN" --protocol email --notification-endpoint YOUR-EMAIL

# 5. Deploy the CloudFormation stack
aws cloudformation deploy \
    --template-file template.yaml \
    --stack-name cur-cost-spike-alerting \
    --capabilities CAPABILITY_IAM \
    --parameter-overrides \
        AthenaDatabase=YOUR-DATABASE \
        AthenaTable=YOUR-TABLE \
        S3QueryResultsLocation=s3://YOUR-BUCKET/athena-results/ \
        CurDataS3Bucket=YOUR-CUR-DATA-BUCKET \
        CostThreshold=500 \
        LambdaCodeS3Bucket=YOUR-CODE-BUCKET \
        LambdaCodeS3Key=lambda.zip \
        SnsTopicArn="$SNS_ARN"
```

### Important: CUR Data Bucket Access

Athena reads directly from S3 when executing queries. The Lambda's IAM role needs `s3:GetObject` and `s3:ListBucket` permissions on the S3 bucket where your CUR data is stored (not just the query results bucket). The `CurDataS3Bucket` parameter grants this access.

To find your CUR data bucket:
- Check the Athena table's `LOCATION` property: `SHOW CREATE TABLE your_database.your_table`
- Or look in the AWS Cost and Usage Reports console under the report's S3 path

### Athena Workgroup Note

If your Athena workgroup has **Managed Query Results** enabled, the Lambda will automatically detect this and skip passing the `ResultConfiguration` parameter. No manual configuration needed — it handles both cases.

## Configuration Parameters

All values are exposed as CloudFormation parameters:

| Parameter | Default | Description |
|-----------|---------|-------------|
| `AthenaDatabase` | *(required)* | Athena database containing CUR data |
| `AthenaTable` | *(required)* | Athena table containing CUR data |
| `S3QueryResultsLocation` | *(required)* | S3 path for Athena query results (must start with `s3://`) |
| `CurDataS3Bucket` | *(required)* | S3 bucket name where CUR data files are stored (no `s3://` prefix) |
| `CostThreshold` | `500` | USD threshold that triggers the alarm |
| `ScheduleExpression` | `rate(1 hour)` | How often the Lambda runs |
| `AlarmEvaluationPeriod` | `3600` | Alarm evaluation period in seconds |
| `MetricNamespace` | `CUR/CostMetrics` | CloudWatch namespace for the metric |
| `LambdaTimeout` | `300` | Lambda timeout in seconds |
| `LambdaMemorySize` | `256` | Lambda memory in MB |
| `LambdaCodeS3Bucket` | *(required)* | S3 bucket holding the Lambda zip |
| `LambdaCodeS3Key` | *(required)* | S3 key for the Lambda zip |
| `SnsTopicArn` | *(required)* | SNS topic ARN for alarm notifications |

## CloudWatch Alarm Details

Once deployed, you can find the metric in the CloudWatch console:

- **Namespace:** `CUR/CostMetrics` (or your configured namespace)
- **Metric name:** `mtd_spend_unblended_gross`
- **Dimension:** `AccountId` = your 12-digit AWS account ID

The alarm configuration:

| Setting | Value |
|---------|-------|
| Statistic | Maximum |
| Period | 3600 seconds (configurable) |
| Evaluation Periods | 1 |
| Comparison | Greater than threshold |
| Missing Data | Treated as `missing` (alarm stays in current state) |

With the default 1-hour schedule, you'll be notified within an hour of exceeding the threshold.

## IAM Permissions

The Lambda function's IAM role follows least-privilege principles:

| Permission | Scope |
|-----------|-------|
| `athena:StartQueryExecution`, `GetQueryExecution`, `GetQueryResults` | All Athena resources |
| `s3:GetObject`, `PutObject`, `GetBucketLocation` | Query results bucket only |
| `s3:GetObject`, `ListBucket`, `GetBucketLocation` | CUR data bucket only |
| `cloudwatch:PutMetricData` | Scoped to configured namespace |
| `glue:GetTable`, `GetDatabase`, `GetPartitions` | Scoped to configured database/table |
| `logs:CreateLogGroup`, `CreateLogStream`, `PutLogEvents` | Lambda log groups only |

## Error Handling

The Lambda returns structured responses for all failure modes:

| Error Type | Cause |
|-----------|-------|
| `CONFIG_ERROR` | Missing environment variables |
| `ATHENA_TIMEOUT` | Query didn't complete within 120 seconds |
| `ATHENA_QUERY_FAILED` | Athena returned FAILED/CANCELLED (permissions, syntax, etc.) |
| `METRIC_PUBLISH_FAILED` | CloudWatch PutMetricData failed after 3 retries |
| `UNEXPECTED_ERROR` | Any other unhandled exception |

Check Lambda logs in CloudWatch Logs (`/aws/lambda/<stack-name>-CostCalculator`) for details.

## Updating the Stack

To change configuration (e.g., threshold or schedule):

```bash
aws cloudformation deploy \
    --template-file template.yaml \
    --stack-name YOUR-STACK-NAME \
    --capabilities CAPABILITY_IAM \
    --parameter-overrides \
        CostThreshold=1000 \
        ScheduleExpression="rate(6 hours)"
```

To update the Lambda code after making changes:

```bash
cd lambda && zip -q ../lambda.zip handler.py && cd ..
aws s3 cp lambda.zip s3://YOUR-CODE-BUCKET/lambda.zip
aws lambda update-function-code \
    --function-name YOUR-STACK-NAME-CostCalculator \
    --s3-bucket YOUR-CODE-BUCKET \
    --s3-key lambda.zip
```

## Removing the Stack

```bash
aws cloudformation delete-stack --stack-name YOUR-STACK-NAME
```

This removes the Lambda, EventBridge rule, CloudWatch alarm, and IAM role. The SNS topic (created by `deploy.sh`) is separate and must be deleted manually:

```bash
aws sns delete-topic --topic-arn YOUR-SNS-TOPIC-ARN
```

## Running Tests Locally

```bash
pip install -r requirements.txt
pytest tests/ -v
```

Tests use mocked AWS services — no real credentials needed.

## Project Structure

```
.
├── deploy.sh              # Guided interactive deployment script
├── lambda/
│   └── handler.py         # Single-file Lambda (query, publish, error handling)
├── template.yaml          # CloudFormation template (all infrastructure)
├── tests/
│   ├── conftest.py        # Shared test fixtures
│   └── test_handler.py    # Unit tests for handler functions
├── requirements.txt       # Test dependencies only (pytest, moto, hypothesis)
└── README.md
```

## License

MIT
