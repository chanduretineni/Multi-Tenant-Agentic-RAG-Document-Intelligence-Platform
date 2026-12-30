# AWS Deployment Guide (EC2 + RDS + ElastiCache + S3)

Concrete production deployment path using managed AWS data services and Docker Compose on EC2 (no Kubernetes, no Terraform required).

**Placeholder convention:** Replace `<ANGLE_BRACKET>` values (`<REGION>`, `<ACCOUNT_ID>`, `<BUCKET_NAME>`, `<HOST>`, `<VPC_ID>`, `<SG_EC2>`, etc.) with your environment's values.

---

## 1. Network & Security Groups

1. **VPC layout:**
   - Place EC2 in a public subnet (or private subnet behind an ALB).
   - Place RDS PostgreSQL and ElastiCache Redis in **private subnets** with no public IP addresses.
2. **Security groups:**
   - **EC2 SG (`<SG_EC2>`):** Inbound `443/tcp` (HTTPS) and `80/tcp` (HTTP -> HTTPS redirect, or HTTP from ALB SG only). **Do NOT open port 22**; use AWS Systems Manager (SSM) Session Manager for shell access.
   - **RDS SG (`<SG_RDS>`):** Inbound `5432/tcp` from `<SG_EC2>` only.
   - **Redis SG (`<SG_REDIS>`):** Inbound `6379/tcp` from `<SG_EC2>` only.
3. **Verify:**
   ```bash
   aws ec2 describe-security-groups --group-ids <SG_EC2> <SG_RDS> <SG_REDIS> \
     --query 'SecurityGroups[*].{Name:GroupName,Inbound:IpPermissions[*].{From:FromPort,To:ToPort,Pairs:UserIdGroupPairs[*].GroupId,Cidrs:IpRanges[*].CidrIp}}'
   ```
   Confirm port `22` is absent from `<SG_EC2>`, and `5432`/`6379` allow only `<SG_EC2>`.

---

## 2. RDS PostgreSQL 16 (`pgvector >= 0.8.0`)

1. **Pick a PostgreSQL 16 minor version** offering `pgvector >= 0.8.0` (hard floor; `0.8.7` is recommended—older `0.8.x` versions on RDS emit a startup warning only).
   ```bash
   aws rds describe-db-engine-versions \
     --engine postgres --engine-version 16 \
     --query 'DBEngineVersions[*].DBEngineVersion'
   ```
2. **Parameter group:**
   - Set `rds.force_ssl = 1`.
   - Increase `maintenance_work_mem` (e.g. `524288` KB = 512 MB) on larger instances to speed up HNSW index builds.
3. **Backups & PITR:** Enable automated backups (retention >= 7 days) and Point-in-Time Recovery (PITR).
4. **Create `vector` extension** as the RDS master user before running migrations:
   ```bash
   psql "postgresql://<MASTER_USER>:<PASSWORD>@<RDS_ENDPOINT>:5432/rag?sslmode=require" \
     -c "CREATE EXTENSION IF NOT EXISTS vector;" \
     -c "SELECT name, default_version, installed_version FROM pg_available_extensions WHERE name='vector';"
   ```
5. **`EMBEDDING_DIM` lock-in:** Set `EMBEDDING_DIM` (e.g., `384` for `BAAI/bge-small-en-v1.5` or `1536` for `text-embedding-3-small`) **before** the first `alembic upgrade head`. Changing it later requires a table/index rebuild.
6. **Connection strings:**
   - `DATABASE_URL_SYNC=postgresql+psycopg://<USER>:<PASS>@<RDS_ENDPOINT>:5432/rag?sslmode=require`
   - `DATABASE_URL_ASYNC=postgresql+asyncpg://<USER>:<PASS>@<RDS_ENDPOINT>:5432/rag?ssl=require`
   - `LANGGRAPH_DATABASE_URL=postgresql://<USER>:<PASS>@<RDS_ENDPOINT>:5432/rag?sslmode=require`

---

## 3. ElastiCache for Redis OSS

The platform has two distinct Redis workloads with different eviction semantics:

| Role | Env Var | Required `maxmemory-policy` | Why |
| :--- | :--- | :--- | :--- |
| **Celery Broker** | `REDIS_BROKER_URL` | `noeviction` | Evicting queued task messages causes silent ingestion job loss. |
| **Cache & Rate Limiter** | `REDIS_CACHE_URL` | `volatile-lru` | Tenant version keys (`rag:{tenant}:ver`) have **no TTL**; `allkeys-lru` would evict them and break cache invalidation. |

- **Recommended topology:** Two separate ElastiCache for Redis OSS (non-cluster) nodes—one configured with `maxmemory-policy=noeviction` and one with `volatile-lru`.
- **Budget demo trade-off:** A single non-cluster Redis OSS node with `noeviction` and logical DBs `/0` (broker) and `/1` (cache) works for low-volume demos, accepting that cache fills can reject writes once `maxmemory` is reached.
- **Lua scripting:** Enabled by default on non-cluster Redis OSS (required by the token-bucket rate limiter).
- **Verify:**
  ```bash
  redis-cli -h <BROKER_HOST> -p 6379 PING
  redis-cli -h <BROKER_HOST> -p 6379 CONFIG GET maxmemory-policy   # expect: noeviction
  redis-cli -h <CACHE_HOST> -p 6379 CONFIG GET maxmemory-policy    # expect: volatile-lru
  ```

---

## 4. S3 Bucket

1. Create a private S3 bucket (`<BUCKET_NAME>`) in `<REGION>`.
2. Enable **Block all public access**.
3. Enable default server-side encryption (**SSE-S3 / AES-256**).
4. Add a lifecycle rule to **abort incomplete multipart uploads** after 7 days.
5. **No static IAM access keys:** Leave `S3_ENDPOINT_URL`, `S3_ACCESS_KEY`, and `S3_SECRET_KEY` unset/empty in `.env.prod`. `boto3` uses the EC2 instance profile credential chain automatically.
6. **Verify:**
   ```bash
   aws s3api get-public-access-block --bucket <BUCKET_NAME>
   aws s3api get-bucket-encryption --bucket <BUCKET_NAME>
   aws s3api get-bucket-lifecycle-configuration --bucket <BUCKET_NAME>
   ```

---

## 5. EC2 Host, IAM Role & ECR

1. **IAM Instance Profile:**
   - Attach an inline/customer-managed policy using [`infra/aws/iam-policy.json`](../infra/aws/iam-policy.json) (with `<BUCKET_NAME>`, `<REGION>`, and `<ACCOUNT_ID>` filled in).
   - Attach AWS managed policy `AmazonEC2ContainerRegistryReadOnly` (for ECR pulls) and `AmazonSSMManagedInstanceCore` (for Session Manager).
2. **Instance sizing:**
   - Each Python worker process that loads local models holds its own in-memory copy of `BAAI/bge-small-en-v1.5` and `cross-encoder/ms-marco-MiniLM-L-6-v2` (~500–700 MB RSS per process).
   - Total model memory scales with `API_WORKERS + CELERY_CONCURRENCY` (default `2 + 2 = 4` processes -> ~2.5–3.5 GB RSS before OS/nginx/request overhead). Size the EC2 instance from your measured Locust/benchmark results (minimum `t3.large` / `m6i.large` 8 GiB RAM recommended for `2 + 2`).
   - **Disable swap** for predictable p95/p99 latency (`sudo swapoff -a` and remove swap entries from `/etc/fstab`).
3. **Install Docker + Compose v2 plugin** and verify:
   ```bash
   docker --version
   docker compose version
   free -h
   swapon --show   # should be empty
   ```
4. **Authenticate to ECR & pull image:**
   ```bash
   export AWS_REGION=<REGION>
   export ECR_IMAGE=<ACCOUNT_ID>.dkr.ecr.<REGION>.amazonaws.com/rag-platform:<IMAGE_TAG>
   aws ecr get-login-password --region "$AWS_REGION" \
     | docker login --username AWS --password-stdin "<ACCOUNT_ID>.dkr.ecr.<REGION>.amazonaws.com"
   docker pull "$ECR_IMAGE"
   ```

---

## 6. Secrets & `.env.prod` Rendering

Store sensitive values in AWS SSM Parameter Store as `SecureString` under `/rag-platform/prod/`:
- `JWT_SECRET` (>= 32 chars)
- `API_KEY_HMAC_SECRET` (>= 32 chars)
- `LLM_API_KEY` (and `COHERE_API_KEY` / `LANGFUSE_SECRET_KEY` if used)
- `DATABASE_URL_SYNC`, `DATABASE_URL_ASYNC`, `LANGGRAPH_DATABASE_URL`

1. **Render `.env.prod` on the EC2 host** (mode `0600`):
   ```bash
   aws ssm get-parameters-by-path \
     --path /rag-platform/prod \
     --with-decryption \
     --region <REGION> \
     --query 'Parameters[*].[Name,Value]' \
     --output text \
   | awk -F'\t' '{sub(".*/", "", $1); print $1 "=" $2}' > infra/aws/.env.prod
   chmod 600 infra/aws/.env.prod
   ```
   Ensure non-secret prod settings (`APP_ENV=prod`, `S3_BUCKET=<BUCKET_NAME>`, `S3_REGION=<REGION>`, `S3_ENDPOINT_URL=`, `LANGGRAPH_STRICT_MSGPACK=true`, `REDIS_BROKER_URL=...`, `REDIS_CACHE_URL=...`, `EMBEDDING_DIM=384`) are also present in `infra/aws/.env.prod`.
2. **Secret rotation notes:**
   - **JWT rotation:** Rotating `JWT_SECRET` immediately invalidates all previously issued JWTs; clients must re-authenticate.
   - **API key rotation:** API keys are hashed with `API_KEY_HMAC_SECRET` (`hmac.compare_digest`). Rotating `API_KEY_HMAC_SECRET` invalidates all existing API keys; re-issue keys before or during rotation.

---

## 7. Preflight & First Deploy

1. **Run preflight checks** inside the app image (or host `.venv`) before starting services:
   ```bash
   docker run --rm --env-file infra/aws/.env.prod "$ECR_IMAGE" \
     python scripts/aws_preflight.py --env-file /proc/self/fd/0 < infra/aws/.env.prod
   # Or directly on host with the repo + .venv:
   python scripts/aws_preflight.py --env-file infra/aws/.env.prod
   ```
   Resolve any `[FAIL]` items before proceeding.
2. **TLS certificates:** Place `fullchain.pem` and `privkey.pem` in `infra/aws/certs/` (or configure `infra/aws/nginx.conf` for HTTP behind an ALB).
3. **Start the stack:**
   ```bash
   docker compose -f infra/aws/compose.prod.yml pull
   docker compose -f infra/aws/compose.prod.yml up -d
   docker compose -f infra/aws/compose.prod.yml ps
   ```

---

## 8. Observability

- **CloudWatch Logs:** [`infra/aws/compose.prod.yml`](../infra/aws/compose.prod.yml) configures the `awslogs` driver writing JSON logs to `${AWSLOGS_GROUP:-/rag-platform/prod}`.
  - Create CloudWatch Logs **Metric Filters** on `{ $.event = "request_summary" }` to chart `$.total_ms`, `$.ttft_ms`, `$.refused`, and `$.status_code >= 500`.
  - Verify logs are arriving:
    ```bash
    aws logs filter-log-events \
      --log-group-name /rag-platform/prod \
      --filter-pattern '{ $.event = "request_summary" }' \
      --limit 5
    ```
- **Langfuse:** Use **Langfuse Cloud** or a **dedicated VM** sized per Langfuse documentation. Do **not** co-host the 7-service Langfuse stack on the small EC2 app instance. Set `LANGFUSE_ENABLED=true`, `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, and `LANGFUSE_SECRET_KEY` in `.env.prod`.

---

## 9. Deploy & Rollback

- **Standard deploy:**
  1. Take a manual RDS snapshot before any schema migration:
     ```bash
     aws rds create-db-snapshot \
       --db-instance-identifier <DB_INSTANCE_ID> \
       --db-snapshot-identifier "rag-pre-deploy-$(date -u +%Y%m%d%H%M)"
     ```
  2. Pull and restart (the one-shot `migrate` service runs `alembic upgrade head` and `scripts/init_checkpointer.py` before `api`/`worker`/`beat` start):
     ```bash
     export ECR_IMAGE=<ACCOUNT_ID>.dkr.ecr.<REGION>.amazonaws.com/rag-platform:<NEW_TAG>
     docker compose -f infra/aws/compose.prod.yml pull
     docker compose -f infra/aws/compose.prod.yml up -d
     ```
- **Rollback:**
  - Migrations are **forward-only**.
  - If no migration ran: set `ECR_IMAGE` to the previous immutable tag and run `docker compose -f infra/aws/compose.prod.yml up -d`.
  - If a migration ran and is incompatible with the previous image: stop `api`/`worker`/`beat`, restore the pre-deploy RDS snapshot, update `DATABASE_URL_*` if restoring to a new instance, and deploy the previous `ECR_IMAGE` tag.

---

## 10. Post-Deploy Smoke & Remote Load Test

1. **Run the end-to-end smoke script** against the public endpoint:
   ```bash
   TOKEN="<ADMIN_JWT>" bash scripts/aws_smoke.sh https://<HOST>
   ```
   This verifies `/readyz`, document upload, ingestion job polling (`COMPLETED`), `/api/v1/retrieval/search`, `/api/v1/chat/stream` SSE, and HITL `/approve`.
2. **Remote Locust run:** Run Locust from a **separate machine** (never from the EC2 app host) against `https://<HOST>`:
   ```bash
   locust -f loadtests/locustfile.py --host https://<HOST> --headless -u 10 -r 2 -t 60s
   ```
   Record in any resulting report that public internet / TLS termination latency is included in the measured response times.
