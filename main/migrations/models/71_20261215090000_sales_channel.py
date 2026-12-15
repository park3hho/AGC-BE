from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        CREATE TABLE IF NOT EXISTS "sales_channel" (
            "id" SERIAL NOT NULL PRIMARY KEY,
            "created_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "updated_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "key" VARCHAR(20) NOT NULL UNIQUE,
            "label" VARCHAR(30) NOT NULL,
            "platform_fee_rate" DECIMAL(5,2),
            "payment_fee_rate" DECIMAL(5,2) NOT NULL DEFAULT 0,
            "min_markup" DECIMAL(5,3) NOT NULL DEFAULT 1.1,
            "min_profit" INT NOT NULL DEFAULT 2000,
            "round_unit" INT NOT NULL DEFAULT 100,
            "card_fx_buffer" DECIMAL(6,4) NOT NULL DEFAULT 1.015,
            "required" JSONB NOT NULL DEFAULT '{}',
            "enabled" BOOL NOT NULL DEFAULT TRUE,
            "is_market" BOOL NOT NULL DEFAULT TRUE,
            "sort" SMALLINT NOT NULL DEFAULT 0,
            "memo" VARCHAR(300)
        );
        COMMENT ON TABLE "sales_channel" IS '판매처 설정 — 수수료 · 판매가 규칙 · 구매 국가별 완료 필수 (2026-12-15)';
        INSERT INTO "sales_channel" ("key","label","platform_fee_rate","payment_fee_rate","required","enabled","is_market","sort","memo") VALUES
          ('coupang','쿠팡',11.66,0,'{"CN": true}',TRUE,TRUE,1,'식품 판매수수료 10.6% + VAT'),
          ('naver','네이버',3,3.63,'{"CN": true}',TRUE,TRUE,2,'스마트스토어 3% + Npay 주문관리 3.63%'),
          ('shop','자사몰',0,3.52,'{"US": true, "JP": true}',TRUE,FALSE,3,'KCP 카드 3.2% + VAT. 미국 · 일본 상품은 자사몰만 판매 (2026-12-15)'),
          ('11st','11번가',13,0,'{}',TRUE,TRUE,4,'해외직구 > 식품 13% (VAT 포함, 셀러오피스 2025-04 표). 가정값'),
          ('gmarket','G마켓',NULL,0,'{}',FALSE,TRUE,5,'ESM 수수료 확정 전 — 수수료 넣으면 계산 켜짐'),
          ('auction','옥션',NULL,0,'{}',FALSE,TRUE,6,'ESM 수수료 확정 전 — 수수료 넣으면 계산 켜짐')
        ON CONFLICT ("key") DO NOTHING;"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """DROP TABLE IF EXISTS "sales_channel";"""