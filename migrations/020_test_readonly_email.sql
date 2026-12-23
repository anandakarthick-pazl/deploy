-- Read-only test runs (no write requests reach the tested app) and the
-- emailed run report.

ALTER TABLE `test_suites`
  ADD COLUMN `read_only`         tinyint(1) NOT NULL DEFAULT 1 AFTER `strict_console`,
  ADD COLUMN `email_mode`        varchar(16) NOT NULL DEFAULT 'always' AFTER `read_only`,
  ADD COLUMN `report_recipients` longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL
                                 CHECK (json_valid(`report_recipients`)) AFTER `email_mode`;

ALTER TABLE `test_runs`
  ADD COLUMN `emailed_to`  varchar(1024) DEFAULT NULL AFTER `error`,
  ADD COLUMN `emailed_at`  datetime DEFAULT NULL AFTER `emailed_to`,
  ADD COLUMN `email_error` varchar(1024) DEFAULT NULL AFTER `emailed_at`;
