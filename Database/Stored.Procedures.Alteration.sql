USE Team12_DB;

DELIMITER //


-- ============================================================
-- Account updates (admin/sponsor acting on another user)
-- ============================================================

DROP PROCEDURE IF EXISTS UpdateDriverAccount //
CREATE PROCEDURE UpdateDriverAccount(
    IN  param_sponsor_user_id INT,
    IN  param_driver_id       INT,
    IN  param_first_name      VARCHAR(50),
    IN  param_last_name       VARCHAR(50),
    IN  param_email           VARCHAR(100),
    OUT param_success         BOOLEAN
)
sp_exit: BEGIN
    DECLARE val_sponsor_id INT;
    DECLARE val_user_id    INT;

    SET param_success = FALSE;

    SELECT sponsor_id INTO val_sponsor_id
    FROM SponsorUser WHERE sponsor_user_id = param_sponsor_user_id;
    IF val_sponsor_id IS NULL THEN
        LEAVE sp_exit;
    END IF;

    SELECT d.user_id INTO val_user_id
    FROM DriverUser d
    JOIN DriverSponsor ds ON ds.driver_id = d.driver_id
    WHERE d.driver_id = param_driver_id
      AND ds.sponsor_id = val_sponsor_id
      AND ds.status IN ('Active', 'Inactive')
    FOR UPDATE;
    IF val_user_id IS NULL THEN
        LEAVE sp_exit;
    END IF;

    IF EXISTS (SELECT 1 FROM UserAccount
               WHERE LOWER(email) = LOWER(param_email)
                 AND user_id <> val_user_id) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'That email is already used by another account.';
    END IF;

    UPDATE DriverUser
    SET first_name = param_first_name, last_name = param_last_name
    WHERE driver_id = param_driver_id;

    UPDATE UserAccount
    SET email = param_email
    WHERE user_id = val_user_id;

    SET param_success = TRUE;
END //


DROP PROCEDURE IF EXISTS UpdateSponsorAccount //
CREATE PROCEDURE UpdateSponsorAccount(
    IN  param_sponsor_user_id INT,
    IN  param_first_name      VARCHAR(50),
    IN  param_last_name       VARCHAR(50),
    IN  param_username        VARCHAR(50),
    IN  param_email           VARCHAR(100),
    IN  param_sponsor_id      INT,
    IN  param_account_locked  BOOLEAN,
    OUT param_success         BOOLEAN
)
sp_exit: BEGIN
    DECLARE val_user_id INT;

    SET param_success = FALSE;

    SELECT user_id INTO val_user_id
    FROM SponsorUser
    WHERE sponsor_user_id = param_sponsor_user_id
    FOR UPDATE;
    IF val_user_id IS NULL THEN
        LEAVE sp_exit;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM Sponsor WHERE sponsor_id = param_sponsor_id) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Choose a sponsor company.';
    END IF;
    IF EXISTS (SELECT 1 FROM UserAccount
               WHERE (username = param_username OR email = param_email)
                 AND user_id <> val_user_id) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'That username or email is already used by another account.';
    END IF;

    UPDATE UserAccount
    SET username        = param_username,
        email           = param_email,
        account_locked  = param_account_locked,
        failed_logins   = IF(param_account_locked, failed_logins, 0)
    WHERE user_id = val_user_id;

    UPDATE SponsorUser
    SET first_name = param_first_name,
        last_name  = param_last_name,
        sponsor_id = param_sponsor_id
    WHERE sponsor_user_id = param_sponsor_user_id;

    SET param_success = TRUE;
END //


DROP PROCEDURE IF EXISTS UpdateAdminAccount //
CREATE PROCEDURE UpdateAdminAccount(
    IN  param_admin_user_id  INT,
    IN  param_first_name     VARCHAR(50),
    IN  param_last_name      VARCHAR(50),
    IN  param_username       VARCHAR(50),
    IN  param_email          VARCHAR(100),
    IN  param_account_locked BOOLEAN,
    OUT param_success        BOOLEAN
)
sp_exit: BEGIN
    DECLARE val_user_id INT;

    SET param_success = FALSE;

    SELECT user_id INTO val_user_id
    FROM AdminUser
    WHERE admin_user_id = param_admin_user_id
    FOR UPDATE;
    IF val_user_id IS NULL THEN
        LEAVE sp_exit;
    END IF;

    IF EXISTS (SELECT 1 FROM UserAccount
               WHERE (username = param_username OR email = param_email)
                 AND user_id <> val_user_id) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'That username or email is already used by another account.';
    END IF;

    UPDATE UserAccount
    SET username       = param_username,
        email          = param_email,
        account_locked = param_account_locked,
        failed_logins  = IF(param_account_locked, failed_logins, 0)
    WHERE user_id = val_user_id;

    UPDATE AdminUser
    SET first_name = param_first_name,
        last_name  = param_last_name
    WHERE admin_user_id = param_admin_user_id;

    SET param_success = TRUE;
END //


-- ============================================================
-- Password changes
-- ============================================================

DROP PROCEDURE IF EXISTS ChangeOwnPassword //
CREATE PROCEDURE ChangeOwnPassword(
    IN param_user_id INT,
    IN param_new_hash VARCHAR(255)
)
BEGIN
    UPDATE UserAccount
    SET password_hash = param_new_hash
    WHERE user_id = param_user_id;

    INSERT INTO PasswordChangeLog (user_id, sponsor_id, changed_by_user_id, change_type)
    VALUES (param_user_id, NULL, param_user_id, 'Self Change');
END //


DROP PROCEDURE IF EXISTS ResetUserPassword //
CREATE PROCEDURE ResetUserPassword(
    IN  param_target_user_id INT,
    IN  param_admin_user_id  INT,
    IN  param_new_hash       VARCHAR(255),
    OUT param_success        BOOLEAN
)
sp_exit: BEGIN
    SET param_success = FALSE;

    IF NOT EXISTS (SELECT 1 FROM UserAccount
                   WHERE user_id = param_target_user_id
                     AND LOWER(user_type) IN ('driver', 'sponsor')) THEN
        LEAVE sp_exit;
    END IF;

    UPDATE UserAccount
    SET password_hash = param_new_hash,
        failed_logins = 0
    WHERE user_id = param_target_user_id;

    INSERT INTO PasswordChangeLog (user_id, sponsor_id, changed_by_user_id, change_type)
    VALUES (param_target_user_id, NULL, param_admin_user_id, 'Admin Reset');

    SET param_success = TRUE;
END //


-- ============================================================
-- Sponsor company
-- ============================================================

DROP PROCEDURE IF EXISTS RenameSponsor //
CREATE PROCEDURE RenameSponsor(
    IN param_sponsor_id INT,
    IN param_new_name   VARCHAR(100)
)
BEGIN
    IF EXISTS (SELECT 1 FROM Sponsor
               WHERE LOWER(sponsor_name) = LOWER(param_new_name)
                 AND sponsor_id <> param_sponsor_id) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Another sponsor company already uses that name.';
    END IF;

    UPDATE Sponsor
    SET sponsor_name = param_new_name
    WHERE sponsor_id = param_sponsor_id;
END //


-- ============================================================
-- Sponsor-user deactivation
-- ============================================================

DROP PROCEDURE IF EXISTS DeactivateSponsorUser //
CREATE PROCEDURE DeactivateSponsorUser(
    IN  param_requester_sponsor_user_id INT,
    IN  param_target_sponsor_user_id    INT,
    OUT param_success                   BOOLEAN
)
sp_exit: BEGIN
    DECLARE val_requester_sponsor_id INT;
    DECLARE val_target_sponsor_id    INT;
    DECLARE val_target_user_id       INT;
    DECLARE val_locked               BOOLEAN;

    SET param_success = FALSE;

    IF param_requester_sponsor_user_id = param_target_sponsor_user_id THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'You cannot deactivate your own login.';
    END IF;

    SELECT sponsor_id INTO val_requester_sponsor_id
    FROM SponsorUser
    WHERE sponsor_user_id = param_requester_sponsor_user_id;
    IF val_requester_sponsor_id IS NULL THEN
        LEAVE sp_exit;
    END IF;

    SELECT su.sponsor_id, su.user_id, ua.account_locked
    INTO val_target_sponsor_id, val_target_user_id, val_locked
    FROM SponsorUser su
    JOIN UserAccount ua ON ua.user_id = su.user_id
    WHERE su.sponsor_user_id = param_target_sponsor_user_id
    FOR UPDATE;
    IF val_target_sponsor_id IS NULL THEN
        LEAVE sp_exit;
    END IF;
    IF val_target_sponsor_id <> val_requester_sponsor_id THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'That user is not at your company.';
    END IF;
    IF val_locked THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'That login is already deactivated.';
    END IF;

    UPDATE UserAccount
    SET account_locked = TRUE
    WHERE user_id = val_target_user_id;

    SET param_success = TRUE;
END //

-- ============================================================
-- Recurring point awards
-- ============================================================

DROP PROCEDURE IF EXISTS AwardPointsToGoodStandingDrivers //
CREATE PROCEDURE AwardPointsToGoodStandingDrivers()
BEGIN
    START TRANSACTION;

    INSERT INTO PointChangeLog (driver_sponsor_id, sponsor_user_id, points_change, reason)
    SELECT ds.driver_sponsor_id,
           NULL,
           pac.points_per_award,
           pac.award_reason
    FROM PointAwardConfig pac
    JOIN DriverSponsor ds ON ds.sponsor_id  = pac.sponsor_id
    JOIN DriverUser    du ON du.driver_id   = ds.driver_id
    JOIN UserAccount   ua ON ua.user_id     = du.user_id
    WHERE pac.enabled               = TRUE
      AND ds.status                 = 'Active'
      AND ua.account_locked         = FALSE;

    UPDATE DriverSponsor ds
    JOIN PointAwardConfig pac ON pac.sponsor_id = ds.sponsor_id
    JOIN DriverUser       du  ON du.driver_id   = ds.driver_id
    JOIN UserAccount      ua  ON ua.user_id     = du.user_id
    SET ds.points = ds.points + pac.points_per_award
    WHERE pac.enabled               = TRUE
      AND ds.status                 = 'Active'
      AND ua.account_locked         = FALSE;

    UPDATE PointAwardConfig
    SET last_run_at = CURRENT_TIMESTAMP
    WHERE enabled = TRUE;

    COMMIT;
END //

DELIMITER ;
