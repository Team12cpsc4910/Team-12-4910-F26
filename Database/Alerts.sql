-- Driver alerts (story 21586: toggle the order-placed alert).
-- Already applied to Team12_DB on RDS on 2026-11-28. Run on any other copy of the
-- database (for example the RC2 test database) to match.

-- Per-driver setting: TRUE = the driver gets an alert when they place a reward order
ALTER TABLE Team12_DB.DriverUser
    ADD COLUMN order_alerts BOOLEAN NOT NULL DEFAULT TRUE;

-- Per-driver setting: TRUE = the driver gets an alert when a sponsor adds or removes points
-- (story 21585, applied separately). Automatic daily awards are alerted by the
-- point_award_alert trigger in Triggers.sql.
ALTER TABLE Team12_DB.DriverUser
    ADD COLUMN point_alerts BOOLEAN NOT NULL DEFAULT TRUE;

-- Alerts shown to drivers on their Alerts page
CREATE TABLE IF NOT EXISTS Team12_DB.DriverNotification (
    notification_id BIGINT NOT NULL AUTO_INCREMENT,
    driver_id INT NOT NULL,
    type VARCHAR(20) NOT NULL,
    message VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_read BOOLEAN NOT NULL DEFAULT FALSE,

    PRIMARY KEY (notification_id),
    FOREIGN KEY (driver_id) REFERENCES Team12_DB.DriverUser(driver_id)
);
