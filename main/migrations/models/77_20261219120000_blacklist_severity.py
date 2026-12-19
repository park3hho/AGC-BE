from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "customer_blacklist" ADD COLUMN IF NOT EXISTS "severity" VARCHAR(2) NOT NULL DEFAULT '하';
        COMMENT ON COLUMN "customer_blacklist"."severity" IS '심각도 (2026-12-19 사용자) — 하: 집운 입고까지 바로, 집운 결제는 2일 더 기다림 · 중: 주문 자체를 2일 더 기다렸다가 처리 · 상: 주문을 받지 않음';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "customer_blacklist" DROP COLUMN IF EXISTS "severity";"""
