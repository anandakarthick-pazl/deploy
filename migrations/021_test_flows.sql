-- Hand-written Playwright flows (qa_runner/flows/<app>/) switched on per
-- suite, and whether flows that create data may run at all.

ALTER TABLE `test_suites`
  ADD COLUMN `flows`             longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL
                                 CHECK (json_valid(`flows`)) AFTER `api_headers`,
  ADD COLUMN `allow_write_flows` tinyint(1) NOT NULL DEFAULT 0 AFTER `read_only`;
