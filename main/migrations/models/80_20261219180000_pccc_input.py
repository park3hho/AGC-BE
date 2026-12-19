from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "market_order" ADD COLUMN IF NOT EXISTS "pccc_input" SMALLINT NOT NULL DEFAULT 0;
        COMMENT ON COLUMN "market_order"."pccc_input" IS '통관부호 기입 방식 — 0 기입안됨 · 1 Auto(마켓이 준 값) · 2 Manual(직접 입력) (2026-12-19)';
        UPDATE "market_order" SET "pccc_input" = 1 WHERE "pccc_enc" IS NOT NULL AND "pccc_enc" <> '';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "market_order" DROP COLUMN IF EXISTS "pccc_input";"""
