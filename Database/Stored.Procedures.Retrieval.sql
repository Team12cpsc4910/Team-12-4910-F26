USE Team12_DB;

DELIMITER //


-- ============================================================
-- Single-user log views
-- ============================================================

DROP PROCEDURE IF EXISTS GetPasswordChangeLogs //
CREATE PROCEDURE GetPasswordChangeLogs(
    IN param_user_id INT
)
BEGIN
    SELECT *
    FROM PasswordChangeLog
    WHERE user_id = param_user_id
    ORDER BY datetime DESC;
END //


DROP PROCEDURE IF EXISTS GetLoginAttemptLogs //
CREATE PROCEDURE GetLoginAttemptLogs(
    IN param_user_id INT
)
BEGIN
    SELECT *
    FROM LoginAttemptLog
    WHERE user_id = param_user_id
    ORDER BY datetime DESC;
END //


DROP PROCEDURE IF EXISTS GetUserAccountInfo //
CREATE PROCEDURE GetUserAccountInfo(
    IN param_user_id INT
)
BEGIN
    DECLARE val_user_type VARCHAR(20);

    SELECT user_type INTO val_user_type
    FROM UserAccount
    WHERE user_id = param_user_id;

    IF val_user_type = 'Driver' THEN
        SELECT ua.*, du.first_name, du.last_name, du.application_status
        FROM UserAccount ua
        JOIN DriverUser du ON ua.user_id = du.user_id
        WHERE ua.user_id = param_user_id;
    ELSEIF val_user_type = 'Sponsor' THEN
        SELECT ua.*, su.first_name, su.last_name, su.sponsor_id, s.sponsor_name
        FROM UserAccount ua
        JOIN SponsorUser su ON ua.user_id = su.user_id
        JOIN Sponsor s      ON su.sponsor_id = s.sponsor_id
        WHERE ua.user_id = param_user_id;
    ELSEIF val_user_type = 'Admin' THEN
        SELECT ua.*, au.first_name, au.last_name
        FROM UserAccount ua
        JOIN AdminUser au ON ua.user_id = au.user_id
        WHERE ua.user_id = param_user_id;
    END IF;
END //


-- ============================================================
-- Sponsor-scoped point change logs
-- ============================================================

DROP PROCEDURE IF EXISTS GetSponsorPointChangeLogs //
CREATE PROCEDURE GetSponsorPointChangeLogs(
    IN param_sponsor_user_id INT,
    IN param_driver_id       INT,
    IN param_start_date      DATETIME,
    IN param_end_date        DATETIME
)
BEGIN
    DECLARE val_sponsor_id INT;

    SELECT sponsor_id INTO val_sponsor_id
    FROM SponsorUser
    WHERE sponsor_user_id = param_sponsor_user_id;

    SELECT
        p.point_log_id,
        p.driver_sponsor_id,
        p.sponsor_user_id,
        p.points_change,
        p.reason,
        p.datetime,
        du.driver_id,
        du.first_name,
        du.last_name
    FROM PointChangeLog p
    JOIN DriverSponsor ds ON ds.driver_sponsor_id = p.driver_sponsor_id
    JOIN DriverUser du    ON du.driver_id = ds.driver_id
    WHERE ds.sponsor_id = val_sponsor_id
      AND (param_driver_id  IS NULL OR ds.driver_id = param_driver_id)
      AND (param_start_date IS NULL OR p.datetime  >= param_start_date)
      AND (param_end_date   IS NULL OR p.datetime  <= param_end_date)
    ORDER BY p.datetime DESC, p.point_log_id DESC;
END //


DROP PROCEDURE IF EXISTS GetDriverPointChangeLogs //
CREATE PROCEDURE GetDriverPointChangeLogs(
    IN param_driver_id  INT,
    IN param_sponsor_id INT,
    IN param_start_date DATETIME,
    IN param_end_date   DATETIME
)
BEGIN
    SELECT
        p.point_log_id,
        p.driver_sponsor_id,
        p.sponsor_user_id,
        p.points_change,
        p.reason,
        p.datetime,
        sp.sponsor_id,
        sp.sponsor_name
    FROM PointChangeLog p
    JOIN DriverSponsor ds ON ds.driver_sponsor_id = p.driver_sponsor_id
    JOIN Sponsor sp       ON sp.sponsor_id = ds.sponsor_id
    WHERE ds.driver_id = param_driver_id
      AND (param_sponsor_id IS NULL OR ds.sponsor_id = param_sponsor_id)
      AND (param_start_date IS NULL OR p.datetime >= param_start_date)
      AND (param_end_date   IS NULL OR p.datetime <= param_end_date)
    ORDER BY p.datetime DESC, p.point_log_id DESC;
END //


-- ============================================================
-- Admin-scoped logs
-- ============================================================

DROP PROCEDURE IF EXISTS GetAdminLoginLogs //
CREATE PROCEDURE GetAdminLoginLogs(
    IN param_user_id    INT,
    IN param_status     VARCHAR(20),
    IN param_start_date DATETIME,
    IN param_end_date   DATETIME
)
BEGIN
    SELECT
        l.login_log_id,
        u.username,
        l.status,
        l.datetime
    FROM LoginAttemptLog l
    INNER JOIN UserAccount u ON l.user_id = u.user_id
    WHERE (param_user_id    IS NULL OR l.user_id = param_user_id)
      AND (param_status     IS NULL OR LOWER(l.status) = LOWER(param_status))
      AND (param_start_date IS NULL OR l.datetime >= param_start_date)
      AND (param_end_date   IS NULL OR l.datetime <= param_end_date)
    ORDER BY l.datetime DESC;
END //


DROP PROCEDURE IF EXISTS GetAdminPasswordChangeLogs //
CREATE PROCEDURE GetAdminPasswordChangeLogs(
    IN param_user_id     INT,
    IN param_change_type VARCHAR(30),
    IN param_start_date  DATETIME,
    IN param_end_date    DATETIME
)
BEGIN
    SELECT
        p.password_log_id,
        u.username AS user_changed,
        c.username AS changed_by_user,
        p.change_type,
        p.datetime
    FROM PasswordChangeLog p
    INNER JOIN UserAccount u ON p.user_id = u.user_id
    INNER JOIN UserAccount c ON p.changed_by_user_id = c.user_id
    WHERE (param_user_id     IS NULL OR p.user_id = param_user_id)
      AND (param_change_type IS NULL OR LOWER(p.change_type) = LOWER(param_change_type))
      AND (param_start_date  IS NULL OR p.datetime >= param_start_date)
      AND (param_end_date    IS NULL OR p.datetime <= param_end_date)
    ORDER BY p.datetime DESC;
END //

DELIMITER ;
