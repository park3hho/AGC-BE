from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        CREATE TABLE IF NOT EXISTS "us_purchase" (
            "id" SERIAL NOT NULL PRIMARY KEY,
            "created_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "updated_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "deleted_at" TIMESTAMPTZ,
            "platform" VARCHAR(20) NOT NULL DEFAULT 'amazon',
            "platform_order_no" VARCHAR(40) NOT NULL,
            "asin" VARCHAR(20),
            "item_usd" DECIMAL(10,2),
            "ship_usd" DECIMAL(10,2),
            "tax_usd" DECIMAL(10,2),
            "total_usd" DECIMAL(10,2),
            "status" VARCHAR(20) NOT NULL DEFAULT 'ordered',
            "tracking_no" VARCHAR(60),
            "eta" VARCHAR(40),
            "purchased_at" TIMESTAMPTZ,
            "note" TEXT,
            "order_id" INT NOT NULL REFERENCES "market_order" ("id") ON DELETE RESTRICT
        );
        COMMENT ON TABLE "us_purchase" IS '미국 구매 (아마존) — 고객 주문 1건에 붙는 기록 (2026-12-19)';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP TABLE IF EXISTS "us_purchase";"""
