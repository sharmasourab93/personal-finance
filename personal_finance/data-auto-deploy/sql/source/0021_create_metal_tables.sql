-- Physical gold and silver, typed by hand. The real rows are loaded from a
-- private file and are never added to this repository.

-- One row for each purchase. The total is the amount in the maintainer's own
-- records. Tax, discount and stones are kept beside it and are not added again.
CREATE TABLE source.metal_purchases (
    purchase_id integer PRIMARY KEY CHECK (purchase_id > 0),
    metal text NOT NULL CHECK (metal IN ('gold', 'silver')),
    -- NULL when the recorded date is not a real one.
    purchased_on date,
    recorded_date text NOT NULL CHECK (btrim(recorded_date) <> ''),
    seller text NOT NULL CHECK (btrim(seller) <> ''),
    description text,
    karat integer CHECK (karat BETWEEN 1 AND 24),
    rate numeric CHECK (rate > 0),
    weight numeric CHECK (weight >= 0),
    making_charges numeric CHECK (making_charges >= 0),
    -- An advance that is used for a later purchase is negative.
    metal_cost numeric,
    stone_cost numeric CHECK (stone_cost >= 0),
    stone_carat numeric CHECK (stone_carat >= 0),
    discount numeric,
    tax numeric CHECK (tax >= 0),
    -- NULL when no total was recorded.
    total numeric,
    -- An advance names the purchase that it was used for.
    used_for integer REFERENCES source.metal_purchases (purchase_id),
    notes text,
    CHECK (used_for <> purchase_id)
);

-- One row for each item that is held.
CREATE TABLE source.metal_items (
    item_code text PRIMARY KEY CHECK (item_code ~ '^[A-Z]+(-[A-Z0-9]+)+$'),
    metal text NOT NULL CHECK (metal IN ('gold', 'silver')),
    item_type text NOT NULL CHECK (btrim(item_type) <> ''),
    -- Karat for gold and fineness for silver, as recorded.
    purity integer CHECK (purity > 0),
    huid text,
    quantity integer CHECK (quantity > 0),
    weight numeric CHECK (weight >= 0),
    actual_weight numeric CHECK (actual_weight >= 0),
    origin text NOT NULL CHECK (origin IN ('purchased', 'inherited')),
    purchase_id integer REFERENCES source.metal_purchases (purchase_id),
    match_quality text CHECK (match_quality IN ('exact', 'likely', 'unsure')),
    notes text,
    -- An inherited item has no purchase, so it can never show a cost.
    CONSTRAINT metal_origin_matches_purchase CHECK (
        CASE origin WHEN 'purchased'
             THEN num_nonnulls(purchase_id, match_quality) = 2
             ELSE num_nonnulls(purchase_id, match_quality) = 0 END
    )
);

CREATE INDEX metal_items_purchase_idx ON source.metal_items (purchase_id);

-- Each item with its share of the purchase. Items bought together share it by
-- weight. An advance lowers the amount of the purchase that used it.
CREATE VIEW source.v_metal_items AS
WITH advances AS (
    SELECT used_for, sum(total) AS total
    FROM source.metal_purchases WHERE used_for IS NOT NULL GROUP BY used_for
), shares AS (
    SELECT item_code,
           weight / nullif(sum(weight) OVER (PARTITION BY purchase_id), 0) AS share
    FROM source.metal_items WHERE purchase_id IS NOT NULL
)
SELECT i.item_code, i.metal, i.item_type, i.purity, i.quantity, i.weight,
       i.actual_weight, i.origin, i.match_quality, p.purchase_id,
       p.purchased_on, p.recorded_date, p.seller, p.rate,
       round(p.making_charges * s.share, 2) AS making_charges,
       round(p.metal_cost * s.share, 2) AS metal_cost,
       round(p.stone_cost * s.share, 2) AS stone_cost,
       round(p.discount * s.share, 2) AS discount,
       round(p.tax * s.share, 2) AS tax,
       round((p.total + coalesce(a.total, 0)) * s.share, 2) AS invested,
       i.notes
FROM source.metal_items AS i
LEFT JOIN source.metal_purchases AS p USING (purchase_id)
LEFT JOIN advances AS a ON a.used_for = p.purchase_id
LEFT JOIN shares AS s USING (item_code);
