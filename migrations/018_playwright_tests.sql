-- Playwright testing: a per-branch test suite (UI pages + API checks), the
-- runs queued through RabbitMQ, and one result row per Playwright test.
--
-- Tests run against the *deployed* URL by packwork-test-worker.service, so a
-- run never touches the branch's working tree.

CREATE TABLE IF NOT EXISTS `test_suites` (
  `id`                  int(10) unsigned NOT NULL AUTO_INCREMENT,
  `branch_id`           int(10) unsigned NOT NULL,
  `base_url`            varchar(512) DEFAULT NULL,
  `api_base_url`        varchar(512) DEFAULT NULL,
  `pages`               longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL
                        CHECK (json_valid(`pages`)),
  `api_checks`          longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL
                        CHECK (json_valid(`api_checks`)),
  `api_headers`         longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL
                        CHECK (json_valid(`api_headers`)),
  `strict_console`      tinyint(1) NOT NULL DEFAULT 0,
  `run_after_deploy`    tinyint(1) NOT NULL DEFAULT 0,
  `after_deploy_preset` varchar(16) NOT NULL DEFAULT 'smoke',
  `warmup_seconds`      int(10) unsigned NOT NULL DEFAULT 10,
  `timeout_seconds`     int(10) unsigned NOT NULL DEFAULT 900,
  `created_at`          datetime NOT NULL DEFAULT current_timestamp(),
  `updated_at`          datetime NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_suite_branch` (`branch_id`),
  CONSTRAINT `fk_suites_branch` FOREIGN KEY (`branch_id`)
      REFERENCES `branches` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `test_runs` (
  `id`            bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  `branch_id`     int(10) unsigned DEFAULT NULL,
  `repo_name`     varchar(128) NOT NULL,
  `branch_name`   varchar(128) NOT NULL,
  `deploy_id`     bigint(20) unsigned DEFAULT NULL,
  `preset`        varchar(16) NOT NULL DEFAULT 'custom',
  `selection`     longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL
                  CHECK (json_valid(`selection`)),
  `status`        enum('queued','running','cancelling','passed','failed','error','cancelled')
                  NOT NULL DEFAULT 'queued',
  `triggered_by`  varchar(128) DEFAULT NULL,
  `trigger_type`  varchar(24) NOT NULL DEFAULT 'manual',
  `total`         int(10) unsigned NOT NULL DEFAULT 0,
  `passed`        int(10) unsigned NOT NULL DEFAULT 0,
  `failed`        int(10) unsigned NOT NULL DEFAULT 0,
  `skipped`       int(10) unsigned NOT NULL DEFAULT 0,
  `flaky`         int(10) unsigned NOT NULL DEFAULT 0,
  `warnings`      int(10) unsigned NOT NULL DEFAULT 0,
  `duration_ms`   int(10) unsigned DEFAULT NULL,
  `error`         text DEFAULT NULL,
  `created_at`    datetime NOT NULL DEFAULT current_timestamp(),
  `started_at`    datetime DEFAULT NULL,
  `finished_at`   datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_runs_branch` (`branch_id`),
  KEY `idx_runs_created` (`created_at`),
  CONSTRAINT `fk_runs_branch` FOREIGN KEY (`branch_id`)
      REFERENCES `branches` (`id`) ON DELETE SET NULL,
  CONSTRAINT `fk_runs_deploy` FOREIGN KEY (`deploy_id`)
      REFERENCES `deploys` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `test_results` (
  `id`          bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  `run_id`      bigint(20) unsigned NOT NULL,
  `project`     varchar(32) NOT NULL,
  `suite`       varchar(16) NOT NULL,
  `title`       varchar(512) NOT NULL,
  `status`      varchar(16) NOT NULL,
  `duration_ms` int(10) unsigned DEFAULT NULL,
  `error`       text DEFAULT NULL,
  `warnings`    longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL
                CHECK (json_valid(`warnings`)),
  `screenshot`  varchar(512) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_results_run` (`run_id`),
  CONSTRAINT `fk_results_run` FOREIGN KEY (`run_id`)
      REFERENCES `test_runs` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
