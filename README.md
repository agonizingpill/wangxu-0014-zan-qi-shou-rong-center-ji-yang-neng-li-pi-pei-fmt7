# 暂栖 · 收容中心寄养能力匹配

石井动物收容中心的三人协调台每天根据入所卡和微信群里的志愿者回执安排短期寄养。体重上限、单独房间和安静天数抄在不同表格里，同一个家庭可能同时答应两只动物，回收动物时也容易漏销一个名额。API 接收入所卡、家庭能力和历史结果，将候选建议交给协调员，最终向交接台提供寄养及返回凭证。

| 角色 | 业务操作 |
|---|---|
| `admin` | 注册家庭，登记历史观察，核销返回，查询审计 |
| `operator` | 建入所卡，发起适配，记录家庭应答和现场交接 |
| `viewer` | 查看入所、能力、候选判断和交接凭证 |

## 运行

```sh
cp .env.example .env
docker compose up -d --build --wait
curl http://127.0.0.1:18433/health
docker compose exec -T backend python -m scripts.seed_demo
docker compose down -v --remove-orphans
```

网关端口 18433，FastAPI 端口 19433，PostgreSQL 端口 17933。接口规范为 `GET /openapi.json`。网关转发 JSON API，任务由独立 worker 从 PostgreSQL 队列领取，Redis 支撑 worker 健康探针。也可在本地 Python 3.11 安装 `backend/requirements.txt`，进入 `backend` 后设置 `DATABASE_URL`、`REDIS_URL`、`PROJECT_ID`、`JWT_SECRET`，分别运行 `uvicorn main:app` 与 `python -m core.queue_worker`。数据库迁移由 API 启动执行。样例环境启用 `SEED_DEMO`。演示账户名为 admin、operator、viewer，对应密码分别为 admin-wangxu-demo、operator-wangxu-demo、viewer-wangxu-demo。本地环境变量可用 `DEMO_ADMIN_PASSWORD`、`DEMO_OPERATOR_PASSWORD`、`DEMO_VIEWER_PASSWORD` 覆盖新建演示账户密码。

## 值班剧本

1. 08:30 查入所卡 `CAT-TAO`，4.8 kg，需要 5 天安静和单独房间。
2. 08:35 核对家庭能力。 `HOME-QIN` 有 1 位，`HOME-TAN` 无单独房间。
3. 08:40 按入所卡提交匹配，查看 worker 结果中的候选及排除理由。
4. 08:55 从同一份适配评估发出家庭邀约。若两张邀约最终争夺同一名额，只有第一份接受能占位。
5. 09:15 记录回执 `QIN-HOME`，入所卡转为预留。
6. 10:20 现场两方核对笼封 `CRATE-009`，登记 `CENTER-A` 和 `QIN-HOME`，动物转寄养。
7. 16:30 若家庭归还动物，由管理员以现场描述登记退还，释放该家庭名额。另一个尚未获接受的邀约可重新登记回执。

## 同窝幼猫整窝同行

有些同窝幼猫分开寄养会拒食，因此两只必须一起进同一个家庭。

1. 协调员用 `POST /litters` 把两只可入所卡登记为一个窝次；窝内动物不能再发起单只邀约。
2. `POST /litters/{id}/matching-reviews` 发起整窝评估。硬约束同时套用两只各自的门槛（物种、体重、安静天数、隔离房），并要求家庭至少空出两个名额；任一不满足即列入排除理由。
3. worker 用同一棵历史决策树分别估两只的完成概率，家庭按两只中的较低概率排位（概率降序、家庭代码升序），结果含每只的分项概率。
4. `POST /litters/offers` 一次创建同一家庭的两张 placement；家庭对整窝只回一次执（`POST /litters/offers/{id}/reply`）。接受时在同一事务里复核两只仍可预留且仍有两个空位：任一动物已被别处预留、或空位不足两个，整窝一只也不占，邀约保持待答。
5. 交接 `POST /litters/offers/{id}/handoff` 核齐两只各自的笼封（两个笼封不得相同，且与全部单只交接共用笼封唯一约束）和两方见证人，两只同时转为寄养。
6. 重试交接不重复开单：已存在整窝凭证时原样返回同一张（`idempotent_replay=true`）。凭证可按邀约 `GET /litters/offers/{id}/voucher` 或凭证代码 `GET /litters/handoff-vouchers/{code}` 查询，两张子交接也能在各自 placement 时间线中查到。

## 匹配与数据

40 条猫与 40 条狗的独立合成历史样本。按物种拟合固定随机种子 29 的三层决策树。输入为重量与上限之比、安静天数余量和隔离条件；输出是所在叶的完成比例，按概率降序、家庭代码升序。预测之前应用物种、体重、安静环境、隔离和容量的硬约束。每种历史需要至少 18 条且正负结果各不少于 4 条。输出保留候选、排除理由、样本数和树深。模型仅用于演示历史交接排序。

`backend/domain` 按入所、家庭、匹配、邀约和监护交接分工，整窝流程在 `litter*.py` 一组模块中复用同一套资格与模型口径；`backend/core` 提供基础设施，`backend/migrations` 执行 PostgreSQL 约束（040 号迁移加入窝次、整窝评估、整窝邀约和整窝交接凭证，并把 placements 扩成单只/整窝两种来源）。物种枚举在 `intake.py` 和入所迁移中定义，邀约状态在邀请迁移和 `offers.py`、`custody.py`、`litter_offers.py` 维护，角色在基础迁移及各路由声明。许可证见 LICENSE。

## 测试

沙箱无 PostgreSQL 服务端时，`backend/tests` 用表驱动的内存假连接（`tests/fake_db.py`）覆盖领域事务，包括整窝排位、原子回执竞态、双笼封交接与幂等凭证：

```sh
cd backend
python -m pytest tests/ -q
python -m ruff check domain core tests
```
