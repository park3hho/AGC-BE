from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "market_order" ADD COLUMN IF NOT EXISTS "memo_manual" TEXT;
        ALTER TABLE "market_order" ADD COLUMN IF NOT EXISTS "memo_auto" JSONB NOT NULL DEFAULT '[]'::jsonb;
        COMMENT ON COLUMN "market_order"."memo_manual" IS '비고 — 사람이 직접 적음 (2026-12-19)';
        COMMENT ON COLUMN "market_order"."memo_auto" IS '비고 — 자동 기입 [{key,text,at,by}] (2026-12-19)';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "market_order" DROP COLUMN IF EXISTS "memo_auto";
        ALTER TABLE "market_order" DROP COLUMN IF EXISTS "memo_manual";"""
