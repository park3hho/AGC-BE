from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "product_option" ADD "amazon_option2" VARCHAR(200);
        COMMENT ON COLUMN "product_option"."amazon_option2" IS '아마존 1개 기준 옵션 표기 (조사 원문) — option2 는 세트 총 단위 표기';
        UPDATE "product_option" o SET "amazon_option2" = regexp_replace(o."option2", '\\s*x\\s*\\d+\\s*개\\s*$', '')
          FROM "product" p WHERE p.id = o.product_id AND p.source_country = 'US' AND o.set_qty > 1;
        UPDATE "product_option" o SET "amazon_option2" = o."option2"
          FROM "product" p WHERE p.id = o.product_id AND p.source_country = 'US' AND o."amazon_option2" IS NULL;
        CREATE TABLE IF NOT EXISTS "overseas_ship_rule" (
            "id" SERIAL NOT NULL PRIMARY KEY,
            "created_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "updated_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "key" VARCHAR(30) NOT NULL UNIQUE,
            "name" VARCHAR(60) NOT NULL,
            "base_usd" DECIMAL(8,2) NOT NULL,
            "duty_free_usd" DECIMAL(8,2),
            "measured_on" DATE,
            "evidence" TEXT
        );
        COMMENT ON TABLE "overseas_ship_rule" IS '해외 직배송 운임 규칙 — 주문당 기본료 + 개당 운임(옵션 1개 배송비 − 기본료), 수량 선형';
        INSERT INTO "overseas_ship_rule" ("key", "name", "base_usd", "duty_free_usd", "measured_on", "evidence") VALUES
          ('amazon_us_kr', '아마존 글로벌 (미국 → 한국)', 6.30, 200, '2026-12-15',
           '결제 직전 화면 실측 (주문 안 함). 닥터페퍼 미니 10팩 1→3→4개 $13.83→$28.88→$36.41 (개당 +$7.525). 블룸 12캔 1→2→3→5개 $18.79→$31.28→$43.77→$68.74 (개당 +$12.49, 50파운드까지 선형). 블룸+몬스터 한 주문 $39.23 = 18.79+26.74−6.30 (기본료 주문당 1번). 아마존 공식: Per Shipment 기본 + Per Item (Korea Expedited 기본 $6.99부터 표기, 실측 $6.30). 목록통관 면세 한도 미국산 $200.')
        ON CONFLICT ("key") DO NOTHING;"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP TABLE IF EXISTS "overseas_ship_rule";
        ALTER TABLE "product_option" DROP COLUMN "amazon_option2";"""
