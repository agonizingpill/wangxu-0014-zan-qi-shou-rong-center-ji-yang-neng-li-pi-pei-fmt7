-- 整窝（同窝两只幼猫）同行寄养：窝次、成员、整窝评估、整窝邀约与整窝交接凭证。

CREATE TABLE litters (
    id bigint PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE litter_members (
    litter bigint NOT NULL REFERENCES litters(id),
    animal text NOT NULL REFERENCES animals(code),
    ordinal smallint NOT NULL CHECK (ordinal IN (1, 2)),
    PRIMARY KEY (litter, ordinal),
    UNIQUE (animal)
);

CREATE TABLE litter_match_reviews (
    id bigint PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    litter bigint NOT NULL REFERENCES litters(id),
    recommendations jsonb NOT NULL,
    training_rows integer NOT NULL CHECK (training_rows > 0),
    model_depth integer NOT NULL CHECK (model_depth > 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE litter_offers (
    id bigint PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    litter bigint NOT NULL REFERENCES litters(id),
    home text NOT NULL REFERENCES foster_homes(code),
    review bigint NOT NULL REFERENCES litter_match_reviews(id),
    status text NOT NULL DEFAULT 'offered'
        CHECK (status IN ('offered', 'accepted', 'handed_over', 'declined')),
    home_confirmation text,
    offered_by text NOT NULL,
    accepted_at timestamptz,
    ended_at timestamptz,
    handoff_code text UNIQUE,
    handed_over_at timestamptz
);

CREATE INDEX litter_offers_litter ON litter_offers(litter);

-- 同一窝同时至多一个进行中的整窝邀约（拒绝/结束后可再发）。
CREATE UNIQUE INDEX one_active_litter_offer
ON litter_offers(litter) WHERE status IN ('offered', 'accepted', 'handed_over');

ALTER TABLE placements DROP CONSTRAINT placements_review_fkey;
ALTER TABLE placements ALTER COLUMN review DROP NOT NULL;
ALTER TABLE placements ADD COLUMN litter_offer bigint REFERENCES litter_offers(id);
ALTER TABLE placements ADD CONSTRAINT placements_review_fkey
    FOREIGN KEY (review) REFERENCES match_reviews(id);
ALTER TABLE placements ADD CONSTRAINT placements_one_source
    CHECK (
        (review IS NOT NULL AND litter_offer IS NULL)
        OR (review IS NULL AND litter_offer IS NOT NULL)
    );

CREATE INDEX placements_litter_offer ON placements(litter_offer);

-- 所有笼封（单只与整窝）都写入 handoff_receipts，共用其 crate_seal 唯一约束。
CREATE TABLE litter_handoff_receipts (
    litter_offer bigint PRIMARY KEY REFERENCES litter_offers(id),
    handoff_code text UNIQUE NOT NULL,
    center_witness text NOT NULL,
    home_witness text NOT NULL,
    handed_over_at timestamptz NOT NULL DEFAULT now(),
    CHECK (center_witness <> home_witness)
);
