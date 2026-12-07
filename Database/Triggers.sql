USE Team12_DB;

DELIMITER //

-- ============================================================
-- Driver application logs
-- ============================================================

DROP TRIGGER IF EXISTS log_new_app //
CREATE TRIGGER log_new_app
AFTER INSERT ON DriverApp
FOR EACH ROW
BEGIN
    INSERT INTO DriverAppLog (app_id, reason, old_state, new_state)
    VALUES (NEW.app_id, 'App submitted', NULL, NEW.state);
END //


DROP TRIGGER IF EXISTS log_updated_app //
CREATE TRIGGER log_updated_app
AFTER UPDATE ON DriverApp
FOR EACH ROW
BEGIN
    INSERT INTO DriverAppLog (app_id, reason, old_state, new_state)
    VALUES (
        NEW.app_id,
        CASE
            WHEN OLD.state <> NEW.state THEN
        
                COALESCE(
                    NULLIF(TRIM(NEW.decision_reason), ''),
                    CONCAT(
                        'Application status changed from ',
                        OLD.state,
                        ' to ',
                        NEW.state
                    )
                )
            ELSE 'App updated'
        
        END,
        OLD.state,
        NEW.state
        );

END //


DROP TRIGGER IF EXISTS log_deleted_app //
CREATE TRIGGER log_deleted_app
AFTER DELETE ON DriverApp
FOR EACH ROW
BEGIN
    INSERT INTO DriverAppLog (app_id, reason, datetime)
    VALUES (OLD.app_id, 'App deleted', CURRENT_TIMESTAMP);
END //

-- ============================================================
-- Account lock and failed-login tracking
-- ============================================================

DROP TRIGGER IF EXISTS password_reset //
CREATE TRIGGER password_reset
AFTER INSERT ON PasswordChangeLog
FOR EACH ROW
BEGIN
    UPDATE UserAccount
    SET login_locked = FALSE,
        failed_logins = 0,
        auth_version = auth_version + 1
    WHERE user_id = NEW.user_id;
    DELETE FROM PasswordResetToken
    WHERE user_id = NEW.user_id;

END //


DROP TRIGGER IF EXISTS reset_failed_logins //
CREATE TRIGGER reset_failed_logins
AFTER INSERT ON LoginAttemptLog
FOR EACH ROW
BEGIN
    IF NEW.status = 'Success' THEN
        UPDATE UserAccount
        SET failed_logins = 0
        WHERE user_id = NEW.user_id;
    END IF;
END //


DROP TRIGGER IF EXISTS increment_failed_logins //
CREATE TRIGGER increment_failed_logins
AFTER INSERT ON LoginAttemptLog
FOR EACH ROW
BEGIN
    IF NEW.status = 'Failure' THEN
        UPDATE UserAccount
        SET login_locked = CASE

            WHEN failed_logins >= 4 THEN TRUE

            ELSE login_locked

        END,

        failed_logins = LEAST(failed_logins + 1, 5)
        WHERE user_id = NEW.user_id;
    END IF;
END //


-- ============================================================
-- Default point-award config on new sponsor
-- ============================================================

DROP TRIGGER IF EXISTS sponsor_default_award_config //
CREATE TRIGGER sponsor_default_award_config
AFTER INSERT ON Sponsor
FOR EACH ROW
BEGIN
    INSERT INTO PointAwardConfig (sponsor_id)
    VALUES (NEW.sponsor_id);
END //


-- ============================================================
-- Point-change alert for automatic point awards
-- The daily award (AwardPointsToGoodStandingDrivers) runs inside the database, so the
-- website never sees it. Award rows have no sponsor user, a positive change, and the
-- sponsor's configured award reason; alert the driver if their point-change alert is on.
-- Sponsor changes (sponsor_user_id set) are alerted by the website, reward orders are
-- negative, and order refunds (cancel / cheaper replacement) have their own reasons, so
-- none of those match.
-- ============================================================

DROP TRIGGER IF EXISTS point_award_alert //
CREATE TRIGGER point_award_alert
AFTER INSERT ON PointChangeLog
FOR EACH ROW
BEGIN
    IF NEW.sponsor_user_id IS NULL AND NEW.points_change > 0 THEN
        INSERT INTO DriverNotification (driver_id, type, message)
        SELECT ds.driver_id, 'points',
               LEFT(CONCAT(s.sponsor_name, ' added ', FORMAT(NEW.points_change, 0),
                           ' points: ', NEW.reason), 255)
        FROM DriverSponsor ds
        JOIN Sponsor s ON s.sponsor_id = ds.sponsor_id
        JOIN DriverUser du ON du.driver_id = ds.driver_id
        WHERE ds.driver_sponsor_id = NEW.driver_sponsor_id
          AND du.point_alerts = TRUE;
    END IF;
END //

DELIMITER ;
