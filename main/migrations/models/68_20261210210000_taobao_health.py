from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        CREATE TABLE IF NOT EXISTS "taobao_health" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "created_at" TIMESTAMPTZ NOT NULL,
    "kind" VARCHAR(20) NOT NULL,
    "ok" BOOL NOT NULL DEFAULT True,
    "risk" BOOL NOT NULL DEFAULT False,
    "ret_summary" VARCHAR(80),
    "item_count" INT,
    "elapsed_ms" INT,
    "source" VARCHAR(10) NOT NULL DEFAULT 'routine',
    "note" VARCHAR(200)
);
CREATE INDEX IF NOT EXISTS "idx_taobao_heal_created_7a1c3e" ON "taobao_health" ("created_at");
CREATE INDEX IF NOT EXISTS "idx_taobao_heal_kind_5b2e91" ON "taobao_health" ("kind");
CREATE INDEX IF NOT EXISTS "idx_taobao_heal_risk_c40d17" ON "taobao_health" ("risk");
COMMENT ON TABLE "taobao_health" IS '타오바오 호출·경고 기록 (2026-12-10) — 접속 이상 문구가 얼마나 나왔는지 센다.';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP TABLE IF EXISTS "taobao_health";"""