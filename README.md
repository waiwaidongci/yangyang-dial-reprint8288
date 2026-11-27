# 钟表字盘返印编码册

小型传统机器学习后端。分组折外平滑目标编码、未知类别回退、四档冻结分档与交班发册锁档。提供台账校验与导入、参数校验与同步计算、结果复核和 CSV 导出。完整业务口径见 [BUSINESS.md](BUSINESS.md)。

## 本地运行

```sh
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19340/api/health
curl -fsS http://127.0.0.1:19340/api/spec
```

API 默认监听 `127.0.0.1:19340`。接口文档在 `/api/docs`，机器可读规范在 `/api/openapi.json`。数据保存在 SQLite 具名卷中，`docker compose down` 后仍可使用。服务首次启动会装载模拟业务数据。

| 本地演示账号 | 口令 | 权限 |
|---|---|---|
| `analyst@demo.local` | `Demo-2611!` | 导入数据、运行计算、核对结果 |
| `admin@demo.local` | `Demo-2611!` | 分析员权限及结果复核 |
| `viewer@demo.local` | `Demo-2611!` | 查阅来源、已批准的结果并导出 CSV |

## API 工作流

1. `POST /api/auth/login` 接收带 `email`、`password` 的 JSON。后续业务请求通过 `Authorization: Bearer <access_token>` 鉴权。
2. `GET /api/spec` 查看 CSV 列、参数和结果口径。`GET /api/datasets` 查找演示台账，或用 `POST /api/datasets` 提交带 `name`、`csv` 的 JSON。
3. `POST /api/runs` 提交 `dataset_id`、`label` 和可选的 `settings`。响应包含运行 ID 及最终状态。`GET /api/runs/{id}` 返回业务指标、表格或失败原因。
4. 负责人用 `POST /api/shifts/begin` 开始交班（同时仅一个进行中的窗口，`GET /api/shifts/current` 查看锁定档号，`POST /api/shifts/close` 结束交班）。
5. 负责人调用 `POST /api/shifts/runs/{id}/dispatch` 发册：首册锁定待检名单内类别的档号，后到册按先发册锁档重算，无解返回 409；重试不会重复发册。
6. 负责人调用 `POST /api/runs/{id}/review`，提交 `decision`（`approved` 或 `rejected`）和 `note`（发册后方可复核）。批准后通过 `GET /api/runs/{id}/export/{table_key}` 下载业务表，档号与档分沿用发册时的快照。表名和字段从运行结果取得。

## 本地检查

```sh
PYTHONPATH=. python3 test_artifacts/domain_checks.py -v
PYTHONPATH=. python3 test_artifacts/workflow_checks.py -v
```

领域检查只依赖 Python 3.11 标准库；工作流检查内置最小 ORM 桩，在没有第三方包的环境也能运行，容器内则以真实 SQLAlchemy/FastAPI 为准。

## 代码与配置

- `backend/src/domain` 实现数据规范、模拟样本和业务算法。
- `backend/src/services` 与 `backend/src/models` 实现台账、计算、用户权限和复核记录。
- `backend/src/routes`、`schemas` 和 `controllers` 提供 FastAPI 接口与输入输出约束。
- `backend/migrations` 和 `backend/scripts` 提供 SQLite 初始化和可重复执行的演示数据装载。

可在 `.env` 中配置 `BACKEND_PORT`、`SEED_DEMO` 和 `JWT_SECRET`。演示账号、默认签名密钥及模拟台账用于本地验证。启用演示数据也可执行 `docker compose exec -T backend python -m scripts.seed_demo`。
