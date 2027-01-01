-- The official price of a fund for each day, from the price history of AMFI.
-- A script adds the prices. A published price does not change, so the script
-- never updates a row, and stops when AMFI shows another price.
CREATE TABLE source.fund_prices (
    isin text NOT NULL CHECK (isin ~ '^INF[A-Z0-9]{8}[0-9]$'),
    price_date date NOT NULL,
    price numeric NOT NULL CHECK (price > 0 AND price < 'Infinity'::numeric),
    -- The number of the fund at AMFI.
    scheme_code integer NOT NULL CHECK (scheme_code > 0),
    loaded_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (isin, price_date)
);
