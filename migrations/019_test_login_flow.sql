-- Login flow for Playwright suites: log in once with a test account, then
-- open the "pages that need login" as that user and (optionally) send the
-- session's token with API checks. Login is enabled when path, username and
-- password are all set.

ALTER TABLE `test_suites`
  ADD COLUMN `login_path`            varchar(512) DEFAULT NULL AFTER `api_headers`,
  ADD COLUMN `login_username`        varchar(255) DEFAULT NULL AFTER `login_path`,
  ADD COLUMN `login_password`        varchar(255) DEFAULT NULL AFTER `login_username`,
  ADD COLUMN `login_success`         varchar(512) DEFAULT NULL AFTER `login_password`,
  ADD COLUMN `login_pre_click`       varchar(255) DEFAULT NULL AFTER `login_success`,
  ADD COLUMN `login_user_selector`   varchar(255) DEFAULT NULL AFTER `login_pre_click`,
  ADD COLUMN `login_pass_selector`   varchar(255) DEFAULT NULL AFTER `login_user_selector`,
  ADD COLUMN `login_submit_selector` varchar(255) DEFAULT NULL AFTER `login_pass_selector`,
  ADD COLUMN `login_token_key`       varchar(128) DEFAULT NULL AFTER `login_submit_selector`,
  ADD COLUMN `login_check_invalid`   tinyint(1) NOT NULL DEFAULT 0 AFTER `login_token_key`,
  ADD COLUMN `api_use_login`         tinyint(1) NOT NULL DEFAULT 0 AFTER `login_check_invalid`,
  ADD COLUMN `private_pages`         longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL
                                     CHECK (json_valid(`private_pages`)) AFTER `pages`;
