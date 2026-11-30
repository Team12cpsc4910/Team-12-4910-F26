-- Sponsor point value (sponsors set the dollar value of a point, default $0.01).
-- Run once on an existing database. The column change runs first, so running it a second
-- time stops at "Duplicate column" without changing anything.

-- GG.deals rewards keep their dollar price, so a new point value can reprice them,
-- and their GG.deals ID, so their price and availability can be looked up again
ALTER TABLE ProductCatalog
    ADD COLUMN price_usd DECIMAL(10,2) NULL,
    ADD COLUMN ggdeals_slug VARCHAR(100) NULL;

-- Existing GG.deals rewards were all priced at 100 points per $1
UPDATE ProductCatalog
SET price_usd = point_cost / 100
WHERE price_usd IS NULL AND description LIKE 'GG.deals US retail price:%';

-- Default point value is $0.01; sponsors left at $0 get the default
ALTER TABLE Sponsor ALTER point_value SET DEFAULT 0.01;

UPDATE Sponsor SET point_value = 0.01 WHERE point_value <= 0;
