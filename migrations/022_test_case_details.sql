-- Per-test detail for the test case and bug reports: the named steps the
-- test went through and the result it expected.

ALTER TABLE `test_results`
  ADD COLUMN `expected` varchar(1024) DEFAULT NULL AFTER `title`,
  ADD COLUMN `steps`    longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL
                        CHECK (json_valid(`steps`)) AFTER `expected`;
