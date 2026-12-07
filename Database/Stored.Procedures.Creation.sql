USE Team12_DB;

DELIMITER //


-- ============================================================
-- Account creation
-- ============================================================

DROP PROCEDURE IF EXISTS CreateDriverAccount //
CREATE PROCEDURE CreateDriverAccount(
    IN  param_username       VARCHAR(50),
    IN  param_email          VARCHAR(100),
    IN  param_password_hash  VARCHAR(255),
    IN  param_first_name     VARCHAR(50),
    IN  param_last_name      VARCHAR(50),
    IN  param_sponsor_id     INT,
    IN  param_driver_status  VARCHAR(20),
    IN  param_initial_points INT,
    OUT param_driver_id      INT,
    OUT param_user_id        INT
)
BEGIN
    INSERT INTO UserAccount (username, email, password_hash, user_type)
    VALUES (param_username, param_email, param_password_hash, 'Driver');
    SET param_user_id = LAST_INSERT_ID();

    INSERT INTO DriverUser (user_id, application_status, first_name, last_name)
    VALUES (param_user_id, param_driver_status, param_first_name, param_last_name);
    SET param_driver_id = LAST_INSERT_ID();

    IF param_sponsor_id IS NOT NULL THEN
        IF NOT EXISTS (SELECT 1 FROM Sponsor WHERE sponsor_id = param_sponsor_id) THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Choose an available sponsor company.';
        END IF;

        INSERT INTO DriverSponsor (driver_id, sponsor_id, points, status)
        VALUES (
            param_driver_id,
            param_sponsor_id,
            IFNULL(param_initial_points, 0),
            IF(param_driver_status = 'Approved', 'Active', 'Inactive')
        );
    END IF;
END //


DROP PROCEDURE IF EXISTS CreateSponsorAccount //
CREATE PROCEDURE CreateSponsorAccount(
    IN  param_username      VARCHAR(50),
    IN  param_email         VARCHAR(100),
    IN  param_password_hash VARCHAR(255),
    IN  param_sponsor_id    INT,
    IN  param_first_name    VARCHAR(50),
    IN  param_last_name     VARCHAR(50),
    OUT param_user_id       INT
)
BEGIN
    IF NOT EXISTS (SELECT 1 FROM Sponsor WHERE sponsor_id = param_sponsor_id) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Choose an available sponsor company.';
    END IF;

    INSERT INTO UserAccount (username, email, password_hash, user_type)
    VALUES (param_username, param_email, param_password_hash, 'Sponsor');
    SET param_user_id = LAST_INSERT_ID();

    INSERT INTO SponsorUser (user_id, sponsor_id, first_name, last_name)
    VALUES (param_user_id, param_sponsor_id, param_first_name, param_last_name);
END //


DROP PROCEDURE IF EXISTS CreateAdminAccount //
CREATE PROCEDURE CreateAdminAccount(
    IN  param_username      VARCHAR(50),
    IN  param_email         VARCHAR(100),
    IN  param_password_hash VARCHAR(255),
    IN  param_first_name    VARCHAR(50),
    IN  param_last_name     VARCHAR(50),
    OUT param_user_id       INT
)
BEGIN
    INSERT INTO UserAccount (username, email, password_hash, user_type)
    VALUES (param_username, param_email, param_password_hash, 'Admin');
    SET param_user_id = LAST_INSERT_ID();

    INSERT INTO AdminUser (user_id, first_name, last_name)
    VALUES (param_user_id, param_first_name, param_last_name);
END //


DROP PROCEDURE IF EXISTS CreateSponsor //
CREATE PROCEDURE CreateSponsor(
    IN  param_sponsor_name VARCHAR(100),
    IN  param_point_value  DECIMAL(10,2),
    OUT param_sponsor_id   INT
)
BEGIN
    INSERT INTO Sponsor (sponsor_name, point_value)
    VALUES (param_sponsor_name, IFNULL(param_point_value, 0.01));
    SET param_sponsor_id = LAST_INSERT_ID();
END //


DROP PROCEDURE IF EXISTS CreateLoginLog //
CREATE PROCEDURE CreateLoginLog(
    IN param_user_id INT,
    IN param_status  VARCHAR(20)
)
BEGIN
    INSERT INTO LoginAttemptLog (user_id, status)
    VALUES (param_user_id, param_status);
END //


-- ============================================================
-- Invoicing
-- ============================================================

DROP PROCEDURE IF EXISTS GenerateSponsorInvoice //
CREATE PROCEDURE GenerateSponsorInvoice(
    IN param_sponsor_id INT,
    IN param_month      INT,   -- 1-12 for January to December
    IN param_year       INT
)
BEGIN
    DECLARE val_point_value DECIMAL(10,2);

    -- Get the sponsor's point-to-dollar conversion rate
    SELECT point_value INTO val_point_value
    FROM Sponsor WHERE sponsor_id = param_sponsor_id;

    -- Return the invoice summary
    SELECT
        s.sponsor_id,
        s.sponsor_name,
        param_month AS billing_month,
        param_year  AS billing_year,
        COUNT(rr.redemption_id) AS total_redemptions,
        COALESCE(SUM(rr.points_spent), 0) AS total_points_spent,
        (COALESCE(SUM(rr.points_spent), 0) * val_point_value) AS total_amount_owed,
        CURRENT_TIMESTAMP AS generated_at
    FROM RewardRedemption rr
    INNER JOIN Sponsor s ON rr.sponsor_id = s.sponsor_id
    WHERE rr.sponsor_id = param_sponsor_id
      AND MONTH(rr.redeemed_at) = param_month
      AND YEAR(rr.redeemed_at)  = param_year
    GROUP BY s.sponsor_id, s.sponsor_name;

    -- Return the line items for the invoice
    SELECT
        rr.redemption_id,
        rr.redeemed_at,
        du.first_name AS driver_first_name,
        du.last_name  AS driver_last_name,
        rr.product_name,
        rr.points_spent,
        (rr.points_spent * val_point_value) AS line_item_cost
    FROM RewardRedemption rr
    INNER JOIN DriverUser du ON rr.driver_id = du.driver_id
    WHERE rr.sponsor_id = param_sponsor_id
      AND MONTH(rr.redeemed_at) = param_month
      AND YEAR(rr.redeemed_at)  = param_year
    ORDER BY rr.redeemed_at ASC;
END //


-- ============================================================
-- Driver applications
-- ============================================================

DROP PROCEDURE IF EXISTS SubmitDriverApplication //
CREATE PROCEDURE SubmitDriverApplication(
    IN  param_driver_id  INT,
    IN  param_sponsor_id INT,
    IN  param_message    VARCHAR(255),
    OUT param_app_id     INT
)
BEGIN
    IF NOT EXISTS (SELECT 1 FROM DriverUser WHERE driver_id = param_driver_id) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Only driver accounts can submit applications.';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM Sponsor WHERE sponsor_id = param_sponsor_id) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Please choose a sponsor.';
    END IF;

    IF EXISTS (SELECT 1 FROM DriverApp
               WHERE driver_id  = param_driver_id
                 AND sponsor_id = param_sponsor_id
                 AND LOWER(state) = 'pending') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'You already have a pending application with this sponsor.';
    END IF;

    INSERT INTO DriverApp (driver_id, sponsor_id, app)
    VALUES (param_driver_id, param_sponsor_id, param_message);
    SET param_app_id = LAST_INSERT_ID();

    UPDATE DriverUser SET application_status = 'Pending'
    WHERE driver_id = param_driver_id
      AND application_status IN ('Not Applied', 'Rejected');
END //


DROP PROCEDURE IF EXISTS EnrollDriverWithSponsor //
CREATE PROCEDURE EnrollDriverWithSponsor(
    IN  param_app_id          INT,
    IN  param_sponsor_user_id INT,
    IN  param_reason          VARCHAR(255),
    OUT param_success         BOOLEAN
)
sp_exit: BEGIN
    DECLARE val_sponsor_id INT;
    DECLARE val_driver_id  INT;
    DECLARE val_state      VARCHAR(20);
    DECLARE val_msg        VARCHAR(255);

    SET param_success = FALSE;

    SELECT sponsor_id INTO val_sponsor_id
    FROM SponsorUser WHERE sponsor_user_id = param_sponsor_user_id;
    IF val_sponsor_id IS NULL THEN
        LEAVE sp_exit;
    END IF;

    SELECT driver_id, state INTO val_driver_id, val_state
    FROM DriverApp
    WHERE app_id = param_app_id AND sponsor_id = val_sponsor_id
    FOR UPDATE;
    IF val_driver_id IS NULL THEN
        LEAVE sp_exit;
    END IF;
    IF LOWER(val_state) <> 'pending' THEN
        SET val_msg = CONCAT('This application has already been ', LOWER(val_state), '.');
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = val_msg;
    END IF;

    IF param_reason IS NULL OR TRIM(param_reason) = '' THEN
        SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'An approval reason is required.';
    END IF;

    SELECT driver_id INTO val_driver_id
    FROM DriverUser
    WHERE driver_id = val_driver_id
    FOR UPDATE;

    IF EXISTS (
        SELECT 1
        FROM DriverSponsor
        WHERE driver_id = val_driver_id
          AND sponsor_id <> val_sponsor_id
          AND status = 'Active'
    ) THEN
        SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT =
            'This driver already has an active sponsor.';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM DriverSponsor
        WHERE driver_id = val_driver_id
          AND sponsor_id = val_sponsor_id
    ) THEN

        UPDATE DriverSponsor
        SET status = 'Active'
        WHERE driver_id = val_driver_id
          AND sponsor_id = val_sponsor_id;

    ELSE

        INSERT INTO DriverSponsor (
            driver_id,
            sponsor_id,
            points,
            status
        )
        VALUES (
            val_driver_id,
            val_sponsor_id,
            0,
            'Active'
        );

    END IF;

    UPDATE DriverApp
    SET state = 'approved',
        decision_reason = TRIM(param_reason)
    WHERE app_id = param_app_id;

    UPDATE DriverUser SET application_status = 'Approved'
    WHERE driver_id = val_driver_id;

    SET param_success = TRUE;
END //


DROP PROCEDURE IF EXISTS RejectDriverApplication //
CREATE PROCEDURE RejectDriverApplication(
    IN  param_app_id          INT,
    IN  param_sponsor_user_id INT,
    IN  param_reason          VARCHAR(255),
    OUT param_success         BOOLEAN
)
sp_exit: BEGIN
    DECLARE val_sponsor_id INT;
    DECLARE val_driver_id  INT;
    DECLARE val_state      VARCHAR(20);
    DECLARE val_msg        VARCHAR(255);

    SET param_success = FALSE;

    SELECT sponsor_id INTO val_sponsor_id
    FROM SponsorUser WHERE sponsor_user_id = param_sponsor_user_id;
    IF val_sponsor_id IS NULL THEN
        LEAVE sp_exit;
    END IF;

    SELECT driver_id, state INTO val_driver_id, val_state
    FROM DriverApp
    WHERE app_id = param_app_id AND sponsor_id = val_sponsor_id
    FOR UPDATE;
    IF val_driver_id IS NULL THEN
        LEAVE sp_exit;
    END IF;
    IF LOWER(val_state) <> 'pending' THEN
        SET val_msg = CONCAT('This application has already been ', LOWER(val_state), '.');
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = val_msg;
    END IF;

    IF param_reason IS NULL OR TRIM(param_reason) = '' THEN
        SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'A rejection reason is required.';
    END IF;

    UPDATE DriverApp
    SET state = 'rejected',
        decision_reason = TRIM(param_reason)
    WHERE app_id = param_app_id;

    IF NOT EXISTS (SELECT 1 FROM DriverApp
                   WHERE driver_id = val_driver_id AND LOWER(state) = 'pending') THEN
        UPDATE DriverUser SET application_status = 'Rejected'
        WHERE driver_id = val_driver_id
          AND application_status = 'Pending';
    END IF;

    SET param_success = TRUE;
END //


-- ============================================================
-- Points and enrollment
-- ============================================================

DROP PROCEDURE IF EXISTS ChangeDriverPoints //
CREATE PROCEDURE ChangeDriverPoints(
    IN  param_sponsor_user_id INT,
    IN  param_driver_id       INT,
    IN  param_points          INT,
    IN  param_reason          VARCHAR(255),
    OUT param_success         BOOLEAN
)
sp_exit: BEGIN
    DECLARE val_sponsor_id     INT;
    DECLARE val_driver_sponsor INT;
    DECLARE val_current_points INT;
    DECLARE val_status         VARCHAR(20);
    DECLARE val_msg            VARCHAR(255);

    SET param_success = FALSE;

    SELECT sponsor_id INTO val_sponsor_id
    FROM SponsorUser WHERE sponsor_user_id = param_sponsor_user_id;
    IF val_sponsor_id IS NULL THEN
        LEAVE sp_exit;
    END IF;

    SELECT driver_sponsor_id, points, status
    INTO val_driver_sponsor, val_current_points, val_status
    FROM DriverSponsor
    WHERE driver_id = param_driver_id AND sponsor_id = val_sponsor_id
    FOR UPDATE;
    IF val_driver_sponsor IS NULL THEN
        LEAVE sp_exit;
    END IF;

    IF val_status <> 'Active' THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Points can only be changed for active drivers in your program.';
    END IF;
    IF val_current_points + param_points < 0 THEN
        SET val_msg = CONCAT(
            'This driver only has ', val_current_points,
            ' points, so you cannot deduct ', -param_points, '.');
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = val_msg;
    END IF;

    UPDATE DriverSponsor SET points = points + param_points
    WHERE driver_sponsor_id = val_driver_sponsor;

    INSERT INTO PointChangeLog (driver_sponsor_id, sponsor_user_id, points_change, reason)
    VALUES (val_driver_sponsor, param_sponsor_user_id, param_points, param_reason);

    SET param_success = TRUE;
END //


DROP PROCEDURE IF EXISTS DropDriverFromSponsor //
CREATE PROCEDURE DropDriverFromSponsor(
    IN  param_sponsor_user_id INT,
    IN  param_driver_id       INT,
    OUT param_success         BOOLEAN
)
sp_exit: BEGIN
    DECLARE val_sponsor_id INT;
    DECLARE val_status     VARCHAR(20);

    SET param_success = FALSE;

    SELECT sponsor_id INTO val_sponsor_id
    FROM SponsorUser WHERE sponsor_user_id = param_sponsor_user_id;
    IF val_sponsor_id IS NULL THEN
        LEAVE sp_exit;
    END IF;

    SELECT status INTO val_status
    FROM DriverSponsor
    WHERE driver_id = param_driver_id AND sponsor_id = val_sponsor_id
    FOR UPDATE;
    IF val_status IS NULL THEN
        LEAVE sp_exit;
    END IF;
    IF val_status <> 'Active' THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Only active drivers in your program can be dropped.';
    END IF;

    UPDATE DriverSponsor SET status = 'Inactive'
    WHERE driver_id = param_driver_id AND sponsor_id = val_sponsor_id;

    IF NOT EXISTS (SELECT 1 FROM DriverSponsor
                   WHERE driver_id = param_driver_id AND status = 'Active') THEN
        UPDATE DriverUser SET application_status = 'Dropped'
        WHERE driver_id = param_driver_id
          AND application_status = 'Approved';
    END IF;
    INSERT INTO DriverNotification (
        driver_id,
        type,
        message
    )
    SELECT
        param_driver_id,
        'status',
        LEFT(CONCAT(
            'You have been dropped from ',
            sponsor_name,
            '. Your existing points and purchase history have been preserved.'
        ), 255)
    FROM Sponsor
    WHERE sponsor_id = val_sponsor_id;

    SET param_success = TRUE;
END //

DELIMITER ;
