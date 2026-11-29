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
    INSERT INTO DriverAppLog (app_id, reason, datetime)
    VALUES (NEW.app_id, 'App submitted', CURRENT_TIMESTAMP);
END //


DROP TRIGGER IF EXISTS log_updated_app //
CREATE TRIGGER log_updated_app
AFTER UPDATE ON DriverApp
FOR EACH ROW
BEGIN
    INSERT INTO DriverAppLog (app_id, reason, datetime)
    VALUES (NEW.app_id, 'App updated', CURRENT_TIMESTAMP);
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
    SET account_locked = FALSE,
        failed_logins  = 0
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
        SET failed_logins = failed_logins + 1,
            account_locked = CASE
                WHEN failed_logins + 1 = 5 THEN TRUE
                ELSE account_locked
            END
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

DELIMITER ;