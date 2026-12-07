USE Team12_DB;

CREATE TABLE `PasswordResetToken` (
    `user_id` int NOT NULL,
    `token_hash` char(64) NOT NULL,
    `requested_at` datetime NOT NULL,
    `expires_at` datetime NOT NULL,

    PRIMARY KEY (`user_id`),
    UNIQUE KEY `token_hash` (`token_hash`),

    CONSTRAINT `PasswordResetToken_ibfk_1`
        FOREIGN KEY (`user_id`)
        REFERENCES `UserAccount` (`user_id`)
        ON DELETE CASCADE

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
