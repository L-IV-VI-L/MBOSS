-- =============================================================================
-- MBOSS 人力资源模块 · 建表脚本
-- 版本   : V1.2
-- 日期   : 2026-11-06
-- 依据   : 《MBOSS人力资源系统_数据库设计.md》V1.2 第三章
-- 变更   : V1.2 将 perf_result 唯一键由 (emp_id, plan_id, period, rule_id)
--          收紧为 (emp_id, project_id, period)，project_id 改 NOT NULL。
--          （规则互斥已定案，见数据库设计 3.5 / §4.3）
-- 目标库 : MySQL 8.0.16+（CHECK 约束需 8.0.16 起才真正生效）
-- 字符集 : utf8mb4 / utf8mb4_0900_ai_ci（中文姓名、emoji 备注均安全）
-- 存储引擎: InnoDB（必须，外键与事务依赖）
--
-- 使用方法 :
--   mysql -u root -p < MBOSS人力资源系统_建表SQL.sql
-- 或在客户端中先执行 CREATE DATABASE 段，再执行其余部分。
--
-- 注意 :
--   1. 表名/列名一律加反引号——`user`、`role`、`rank`、`condition` 等在 MySQL 8 中
--      是关键字或保留字，不加反引号会报语法错误。
--   2. 建表顺序不可打乱：本脚本按外键依赖排列，从被引用方到引用方。
--      若要调整，请保持「先父后子」。
--   3. 金额一律 DECIMAL(12,2)，禁止 FLOAT/DOUBLE。参见 SRS NFR-011a。
-- =============================================================================

SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 1;

CREATE DATABASE IF NOT EXISTS `mboss_hr`
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_0900_ai_ci;

USE `mboss_hr`;


-- =============================================================================
-- 一、组织结构域
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. department 部门表
-- -----------------------------------------------------------------------------
CREATE TABLE `department` (
  `id`                  BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
  `name`                VARCHAR(64)  NOT NULL                COMMENT '部门名称',
  `level`               INT          DEFAULT NULL            COMMENT '部门级别，1=一级部门',
  `parent_id`           BIGINT       DEFAULT NULL            COMMENT '上级部门，NULL=顶级',
  `feishu_department_id` VARCHAR(64) DEFAULT NULL            COMMENT '飞书部门ID(od-xxxx)，未同步为NULL',
  `feishu_sync_state`   VARCHAR(16)  DEFAULT 'PENDING'       COMMENT 'PENDING/SYNCED/FAILED/OFF',
  `feishu_synced_at`    DATETIME     DEFAULT NULL            COMMENT '最近同步成功时间',
  `feishu_sync_error`   VARCHAR(512) DEFAULT NULL            COMMENT '最近失败原因',
  `feishu_retry_count`  INT          NOT NULL DEFAULT 0      COMMENT '连续失败次数',
  `created_at`          DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`          DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_dept_feishu` (`feishu_department_id`),
  KEY `idx_dept_parent` (`parent_id`),
  KEY `idx_dept_sync` (`feishu_sync_state`),
  KEY `idx_dept_level` (`level`),
  CONSTRAINT `fk_dept_parent` FOREIGN KEY (`parent_id`) REFERENCES `department` (`id`) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='部门表';


-- -----------------------------------------------------------------------------
-- 2. job 岗位表
-- -----------------------------------------------------------------------------
CREATE TABLE `job` (
  `id`                 BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
  `dept_id`            BIGINT       DEFAULT NULL            COMMENT '所属部门',
  `name`               VARCHAR(64)  NOT NULL                COMMENT '岗位名称(即职务)',
  `grade_level`        INT          DEFAULT NULL            COMMENT '岗级(属岗，非属人)',
  `feishu_position_id` VARCHAR(64)  DEFAULT NULL            COMMENT '飞书职务ID',
  `feishu_sync_state`  VARCHAR(16)  DEFAULT 'PENDING'       COMMENT 'PENDING/SYNCED/FAILED/OFF',
  `feishu_synced_at`   DATETIME     DEFAULT NULL,
  `feishu_sync_error`  VARCHAR(512) DEFAULT NULL,
  `feishu_retry_count` INT          NOT NULL DEFAULT 0,
  `created_at`         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_job_feishu` (`feishu_position_id`),
  KEY `idx_job_dept` (`dept_id`),
  KEY `idx_job_sync` (`feishu_sync_state`),
  CONSTRAINT `fk_job_dept` FOREIGN KEY (`dept_id`) REFERENCES `department` (`id`) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='岗位表';


-- -----------------------------------------------------------------------------
-- 3. employee 员工表（自然人 + 当前任职快照）
-- -----------------------------------------------------------------------------
-- 说明：
--   本表 = 人(终身不变) + 他现在的任职状态(会变)。
--   任职变化时：同事务内更新本表快照 + 向 emp_assignment 追加一条历史段。
--   dept_id / job_id / job_level / manager_id / hire_date / leave_date /
--   probation_months / regular_date / emp_type 均为「当前任职快照」。
-- -----------------------------------------------------------------------------
CREATE TABLE `employee` (
  `id`                 BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
  -- 自然人信息
  `name`               VARCHAR(64)  NOT NULL                COMMENT '姓名',
  `emp_no`             VARCHAR(32)  NOT NULL                COMMENT '工号(全局唯一，不回收不复用)',
  `phone`              VARCHAR(20)  DEFAULT NULL            COMMENT '手机号',
  `id_card`            VARBINARY(255) DEFAULT NULL          COMMENT '身份证号(AES-256-GCM 密文，密文长度远超18字符，故不能声明为VARCHAR(18))',
  `id_card_hash`       CHAR(64)     DEFAULT NULL            COMMENT '身份证号的 SHA-256(hex)，仅用于查重与精确检索；唯一键见下',
  `emergency_contact`  VARCHAR(20)  DEFAULT NULL            COMMENT '紧急联系人手机号',
  `address`            VARCHAR(255) DEFAULT NULL            COMMENT '家庭住址',
  -- 当前任职快照
  `dept_id`            BIGINT       DEFAULT NULL            COMMENT '当前部门',
  `job_id`             BIGINT       DEFAULT NULL            COMMENT '当前岗位',
  `job_level`          VARCHAR(32)  DEFAULT NULL            COMMENT '当前职级(如P6/M2)，属人',
  `manager_id`         BIGINT       DEFAULT NULL            COMMENT '直属上级(自关联)',
  `hire_date`          DATE         DEFAULT NULL            COMMENT '当前任职入职日期',
  `leave_date`         DATE         DEFAULT NULL            COMMENT '离职日期，在岗为NULL',
  `probation_months`   INT          DEFAULT NULL            COMMENT '试用期月数',
  `regular_date`       DATE         DEFAULT NULL            COMMENT '转正日期，未转正为NULL',
  `emp_type`           VARCHAR(16)  DEFAULT NULL            COMMENT '员工类型：正式员工/试用期/实习生',
  -- 飞书同步
  `feishu_person_id`   VARCHAR(64)  DEFAULT NULL            COMMENT '飞书人事自然人ID',
  `feishu_sync_state`  VARCHAR(16)  DEFAULT 'PENDING'       COMMENT 'PENDING/SYNCED/FAILED/OFF',
  `feishu_synced_at`   DATETIME     DEFAULT NULL,
  `feishu_sync_error`  VARCHAR(512) DEFAULT NULL,
  `feishu_retry_count` INT          NOT NULL DEFAULT 0,
  -- 公共
  `created_at`         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `deleted_at`         DATETIME     DEFAULT NULL            COMMENT '软删除标记',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_emp_no` (`emp_no`),
  UNIQUE KEY `uk_emp_id_card_hash` (`id_card_hash`),
  UNIQUE KEY `uk_emp_feishu_person` (`feishu_person_id`),
  KEY `idx_emp_dept` (`dept_id`),
  KEY `idx_emp_job` (`job_id`),
  KEY `idx_emp_manager` (`manager_id`),
  KEY `idx_emp_hire` (`hire_date`),
  KEY `idx_emp_type` (`emp_type`),
  KEY `idx_emp_sync` (`feishu_sync_state`),
  KEY `idx_emp_name` (`name`),
  KEY `idx_emp_leave` (`leave_date`),
  CONSTRAINT `fk_emp_dept`    FOREIGN KEY (`dept_id`)    REFERENCES `department` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `fk_emp_job`     FOREIGN KEY (`job_id`)     REFERENCES `job` (`id`)        ON DELETE RESTRICT,
  CONSTRAINT `fk_emp_manager` FOREIGN KEY (`manager_id`) REFERENCES `employee` (`id`)   ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='员工表(自然人+当前任职快照)';


-- -----------------------------------------------------------------------------
-- 4. emp_assignment 任职段表（只追加）
-- -----------------------------------------------------------------------------
-- 说明：一条 = 一段任职。入职/转岗/晋升/再入职各追加一条，历史段永不修改。
--       区间 [start_date, end_date) 不重叠、每人最多一段 end_date IS NULL，
--       这两条 MySQL 无法用约束表达，由应用层校验（见文末一致性清单）。
-- -----------------------------------------------------------------------------
CREATE TABLE `emp_assignment` (
  `id`                   BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
  `emp_id`               BIGINT       NOT NULL                COMMENT '员工',
  `emp_no`               VARCHAR(32)  NOT NULL                COMMENT '本段工号快照',
  `dept_id`              BIGINT       DEFAULT NULL            COMMENT '本段部门',
  `job_id`               BIGINT       DEFAULT NULL            COMMENT '本段岗位',
  `job_level`            VARCHAR(32)  DEFAULT NULL            COMMENT '本段职级',
  `manager_id`           BIGINT       DEFAULT NULL            COMMENT '本段直属上级',
  `emp_type`             VARCHAR(16)  DEFAULT NULL            COMMENT '本段员工类型',
  `probation_months`     INT          DEFAULT NULL            COMMENT '本段试用期月数',
  `regular_date`         DATE         DEFAULT NULL            COMMENT '本段转正日期',
  `start_date`           DATE         NOT NULL                COMMENT '本段起始日',
  `end_date`             DATE         DEFAULT NULL            COMMENT '本段结束日，NULL=在任',
  `change_type`          VARCHAR(16)  DEFAULT NULL            COMMENT 'HIRE/TRANSFER/PROMOTE/REHIRE',
  `feishu_employment_id` VARCHAR(64)  DEFAULT NULL            COMMENT '飞书任职ID',
  `feishu_job_data_id`   VARCHAR(64)  DEFAULT NULL            COMMENT '飞书任职数据ID',
  `feishu_sync_state`    VARCHAR(16)  DEFAULT 'PENDING',
  `feishu_synced_at`     DATETIME     DEFAULT NULL,
  `feishu_sync_error`    VARCHAR(512) DEFAULT NULL,
  `feishu_retry_count`   INT          NOT NULL DEFAULT 0,
  `created_at`           DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_assign_feishu` (`feishu_employment_id`),
  KEY `idx_assign_emp_start` (`emp_id`, `start_date`),
  KEY `idx_assign_dept` (`dept_id`),
  KEY `idx_assign_job` (`job_id`),
  KEY `idx_assign_open` (`emp_id`, `end_date`),
  KEY `idx_assign_sync` (`feishu_sync_state`),
  CONSTRAINT `fk_assign_emp`     FOREIGN KEY (`emp_id`)     REFERENCES `employee` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `fk_assign_dept`    FOREIGN KEY (`dept_id`)    REFERENCES `department` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `fk_assign_job`     FOREIGN KEY (`job_id`)     REFERENCES `job` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `fk_assign_manager` FOREIGN KEY (`manager_id`) REFERENCES `employee` (`id`) ON DELETE SET NULL,
  CONSTRAINT `ck_assign_range` CHECK (`end_date` IS NULL OR `end_date` >= `start_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='任职段表(只追加，历史流水)';


-- =============================================================================
-- 二、项目与绩效域
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 5. project 项目表
-- -----------------------------------------------------------------------------
CREATE TABLE `project` (
  `id`         BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
  `name`       VARCHAR(128) NOT NULL                COMMENT '项目名称',
  `source`     VARCHAR(16)  DEFAULT 'manual'        COMMENT '数据来源：manual=手工/外部系统',
  `ext_ref`    VARCHAR(64)  DEFAULT NULL            COMMENT '项目管理系统侧项目ID',
  `created_at` DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_project_name` (`name`),
  KEY `idx_project_ext` (`ext_ref`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='项目表';


-- -----------------------------------------------------------------------------
-- 6. emp_project 员工-项目关联表（带生效期间）
-- -----------------------------------------------------------------------------
-- 说明：同一人可两次进出同一项目，故不能按 (emp_id, project_id) 去重。
--       上限 10 个进行中项目由应用层校验。
-- -----------------------------------------------------------------------------
CREATE TABLE `emp_project` (
  `id`           BIGINT      NOT NULL AUTO_INCREMENT COMMENT '主键',
  `emp_id`       BIGINT      NOT NULL,
  `project_id`   BIGINT      NOT NULL,
  `start_period` VARCHAR(16) DEFAULT NULL            COMMENT '参与起始账期 YYYY-MM，NULL=自建档起',
  `end_period`   VARCHAR(16) DEFAULT NULL            COMMENT '参与结束账期，NULL=至今仍在',
  `created_at`   DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_ep_emp` (`emp_id`),
  KEY `idx_ep_project` (`project_id`),
  KEY `idx_ep_emp_open` (`emp_id`, `end_period`),
  CONSTRAINT `fk_ep_emp`     FOREIGN KEY (`emp_id`)     REFERENCES `employee` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `fk_ep_project` FOREIGN KEY (`project_id`) REFERENCES `project` (`id`)  ON DELETE RESTRICT,
  CONSTRAINT `ck_ep_range` CHECK (`end_period` IS NULL OR `start_period` IS NULL OR `end_period` >= `start_period`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='员工-项目关联表';


-- -----------------------------------------------------------------------------
-- 7. perf_plan 绩效方案表
-- -----------------------------------------------------------------------------
CREATE TABLE `perf_plan` (
  `id`          BIGINT      NOT NULL AUTO_INCREMENT COMMENT '主键',
  `name`        VARCHAR(64) NOT NULL                COMMENT '方案名称',
  `project_id`  BIGINT      NOT NULL                COMMENT '所属项目(方案按项目配置)',
  `calc_method` VARCHAR(16) NOT NULL                COMMENT 'GSV/净结款/净利润',
  `status`      TINYINT     NOT NULL DEFAULT 1      COMMENT '1=启用 0=停用',
  `created_at`  DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`  DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_plan_project` (`project_id`),
  KEY `idx_plan_project_status` (`project_id`, `status`),
  CONSTRAINT `fk_plan_project` FOREIGN KEY (`project_id`) REFERENCES `project` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `ck_plan_method` CHECK (`calc_method` IN ('GSV', '净结款', '净利润'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='绩效方案表';


-- -----------------------------------------------------------------------------
-- 8. perf_rule 绩效规则表
-- -----------------------------------------------------------------------------
-- 注意：`rank` 在 MySQL 8.0 是保留字（窗口函数 RANK），必须加反引号。
-- -----------------------------------------------------------------------------
CREATE TABLE `perf_rule` (
  `id`        BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
  `plan_id`   BIGINT       NOT NULL                COMMENT '关联方案',
  `rule_type` VARCHAR(16)  NOT NULL                COMMENT '业绩排名/平分/自定义佣金',
  `rank`      INT          DEFAULT NULL            COMMENT '排名(业绩排名规则用)',
  `rate`      DECIMAL(6,4) DEFAULT NULL            COMMENT '佣金比例，如0.0300=3%',
  `job_id`    BIGINT       DEFAULT NULL            COMMENT '自定义佣金关联岗位(可空)',
  `created_at` DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_rule_plan` (`plan_id`),
  KEY `idx_rule_job` (`job_id`),
  CONSTRAINT `fk_rule_plan` FOREIGN KEY (`plan_id`) REFERENCES `perf_plan` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `fk_rule_job`  FOREIGN KEY (`job_id`)  REFERENCES `job` (`id`)       ON DELETE RESTRICT,
  CONSTRAINT `ck_rule_type` CHECK (`rule_type` IN ('业绩排名', '平分', '自定义佣金')),
  CONSTRAINT `ck_rule_rate` CHECK (`rate` IS NULL OR (`rate` >= 0 AND `rate` <= 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='绩效规则表';


-- -----------------------------------------------------------------------------
-- 9. perf_result 绩效结果表
-- -----------------------------------------------------------------------------
-- 说明：一条 = 员工 × 项目 × 账期，且只能有一条。
--       一人挂 N 个项目即 N 条，最终绩效 = 各条 final_amount 之和。
--
-- 唯一键取 (emp_id, project_id, period) 而非 (emp_id, plan_id, period)：
--   业务规则是「一个人在一个项目里只能有一个绩效规则」（已确认：规则互斥、不叠加）。
--   而项目与方案是 1:N —— 同一项目可配多套方案。若唯一键只到方案层，
--   项目配了两套方案时同一个人会被算两次分成，数据库拦不住，钱就多发。
--   用项目做维度，这条规则由数据库直接保证。
--
--   project_id 因此由「冗余列」升级为「键的一部分」，改 NOT NULL；
--   写入时必须从 perf_plan.project_id 带出，不允许人工填（见文末约束 5）。
-- -----------------------------------------------------------------------------
CREATE TABLE `perf_result` (
  `id`          BIGINT        NOT NULL AUTO_INCREMENT COMMENT '主键',
  `emp_id`      BIGINT        NOT NULL,
  `period`      VARCHAR(16)   NOT NULL                COMMENT '账期 YYYY-MM',
  `project_id`  BIGINT        NOT NULL                COMMENT '关联项目(必填，唯一键维度)',
  `plan_id`     BIGINT        NOT NULL                COMMENT '关联方案',
  `rule_id`     BIGINT        NOT NULL                COMMENT '命中的规则(快照，说明这笔按哪条规则算)',
  `base_amount` DECIMAL(14,2) DEFAULT NULL            COMMENT '佣金基数(GSV/净结款/净利润)',
  `rate`        DECIMAL(6,4)  DEFAULT NULL            COMMENT '命中规则的比例(快照)',
  `calc_amount` DECIMAL(12,2) DEFAULT NULL            COMMENT '系统计算金额 = 基数 × 比例',
  `adjust`      DECIMAL(12,2) DEFAULT NULL            COMMENT '手工调整(加/减)',
  `final_amount` DECIMAL(12,2) DEFAULT NULL           COMMENT '最终金额 = calc_amount + adjust',
  `rank_no`     INT           DEFAULT NULL            COMMENT '该项目当期业绩排名(用于回溯)',
  `created_at`  DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`  DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_perf_result` (`emp_id`, `project_id`, `period`),
  KEY `idx_pr_period` (`period`),
  KEY `idx_pr_project_period` (`project_id`, `period`),
  KEY `idx_pr_plan_period` (`plan_id`, `period`),
  KEY `idx_pr_rule` (`rule_id`),
  CONSTRAINT `fk_pr_emp`     FOREIGN KEY (`emp_id`)     REFERENCES `employee` (`id`)  ON DELETE RESTRICT,
  CONSTRAINT `fk_pr_plan`    FOREIGN KEY (`plan_id`)    REFERENCES `perf_plan` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `fk_pr_rule`    FOREIGN KEY (`rule_id`)    REFERENCES `perf_rule` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `fk_pr_project` FOREIGN KEY (`project_id`) REFERENCES `project` (`id`)   ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='绩效结果表';


-- =============================================================================
-- 三、月度事实表（四张平行，均以「员工 + 账期」为轴）
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 10. attendance 出勤表
-- -----------------------------------------------------------------------------
CREATE TABLE `attendance` (
  `id`          BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
  `emp_id`      BIGINT       NOT NULL,
  `period`      VARCHAR(16)  NOT NULL                COMMENT '账期 YYYY-MM',
  `actual_days` DECIMAL(5,2) DEFAULT NULL            COMMENT '实际出勤天数(飞书打卡/手工)',
  `due_days`    DECIMAL(5,2) DEFAULT NULL            COMMENT '应出勤天数(后台填写)',
  `created_at`  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_att_emp_period` (`emp_id`, `period`),
  KEY `idx_att_period` (`period`),
  CONSTRAINT `fk_att_emp` FOREIGN KEY (`emp_id`) REFERENCES `employee` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `ck_att_days` CHECK (
    (`actual_days` IS NULL OR `actual_days` >= 0) AND
    (`due_days`    IS NULL OR `due_days`    >= 0)
  )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='出勤表';


-- -----------------------------------------------------------------------------
-- 11. salary 薪资构成表
-- -----------------------------------------------------------------------------
-- 说明：reward / other_penalty 二选一，由 CHECK 保证。
--       perf_amount 是冗余快照，以 perf_result 实时汇总为准。
-- -----------------------------------------------------------------------------
CREATE TABLE `salary` (
  `id`                 BIGINT        NOT NULL AUTO_INCREMENT COMMENT '主键',
  `emp_id`             BIGINT        NOT NULL,
  `period`             VARCHAR(16)   NOT NULL                COMMENT '账期 YYYY-MM',
  `base_pay`           DECIMAL(12,2) DEFAULT NULL            COMMENT '基本工资(=底薪)',
  `post_pay`           DECIMAL(12,2) DEFAULT NULL            COMMENT '岗位工资',
  `assess_pay`         DECIMAL(12,2) DEFAULT NULL            COMMENT '考核工资',
  `subsidy_transport`  DECIMAL(12,2) DEFAULT NULL            COMMENT '交通补贴',
  `subsidy_meal`       DECIMAL(12,2) DEFAULT NULL            COMMENT '餐费补贴',
  `subsidy_edu`        DECIMAL(12,2) DEFAULT NULL            COMMENT '学历补贴',
  `subsidy_comm`       DECIMAL(12,2) DEFAULT NULL            COMMENT '通信补贴',
  `subsidy_secret`     DECIMAL(12,2) DEFAULT NULL            COMMENT '保密补贴',
  `subsidy_other`      DECIMAL(12,2) DEFAULT NULL            COMMENT '其他补贴',
  `perf_amount`        DECIMAL(12,2) DEFAULT NULL            COMMENT '绩效合计(冗余快照)',
  `penalty`            DECIMAL(12,2) DEFAULT NULL            COMMENT '扣罚(手工输入，正数)',
  `reward`             DECIMAL(12,2) DEFAULT NULL            COMMENT '奖励(正数)，与 other_penalty 二选一',
  `other_penalty`      DECIMAL(12,2) DEFAULT NULL            COMMENT '扣罚·其他(正数)，与 reward 二选一',
  `created_at`         DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`         DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_salary_emp_period` (`emp_id`, `period`),
  KEY `idx_salary_period` (`period`),
  CONSTRAINT `fk_salary_emp` FOREIGN KEY (`emp_id`) REFERENCES `employee` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `ck_salary_reward_xor` CHECK (`reward` IS NULL OR `other_penalty` IS NULL)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='薪资构成表';


-- -----------------------------------------------------------------------------
-- 12. social 社保表
-- -----------------------------------------------------------------------------
CREATE TABLE `social` (
  `id`          BIGINT        NOT NULL AUTO_INCREMENT COMMENT '主键',
  `emp_id`      BIGINT        NOT NULL,
  `period`      VARCHAR(16)   NOT NULL                COMMENT '账期 YYYY-MM',
  `base`        DECIMAL(12,2) DEFAULT NULL            COMMENT '社保缴费基数(手工输入)',
  `p_pension`   DECIMAL(12,2) DEFAULT NULL            COMMENT '个人养老',
  `p_medical`   DECIMAL(12,2) DEFAULT NULL            COMMENT '个人医疗',
  `p_unemp`     DECIMAL(12,2) DEFAULT NULL            COMMENT '个人失业',
  `p_total`     DECIMAL(12,2) DEFAULT NULL            COMMENT '个人应缴合计',
  `c_pension`   DECIMAL(12,2) DEFAULT NULL            COMMENT '单位养老',
  `c_medical`   DECIMAL(12,2) DEFAULT NULL            COMMENT '单位医疗',
  `c_unemp`     DECIMAL(12,2) DEFAULT NULL            COMMENT '单位失业',
  `c_total`     DECIMAL(12,2) DEFAULT NULL            COMMENT '单位应缴合计',
  `created_at`  DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`  DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_social_emp_period` (`emp_id`, `period`),
  KEY `idx_social_period` (`period`),
  CONSTRAINT `fk_social_emp` FOREIGN KEY (`emp_id`) REFERENCES `employee` (`id`) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='社保表';


-- =============================================================================
-- 四、平台权限域（角色 → 四层权限）
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 13. permission 权限项表（自关联树：菜单 → 页面 → 操作 / 字段）
-- -----------------------------------------------------------------------------
CREATE TABLE `permission` (
  `id`        BIGINT      NOT NULL AUTO_INCREMENT COMMENT '主键',
  `parent_id` BIGINT      DEFAULT NULL            COMMENT '上级权限项',
  `perm_type` VARCHAR(16) NOT NULL                COMMENT 'MENU/ACTION/FIELD',
  `code`      VARCHAR(64) NOT NULL                COMMENT '权限标识，如 hr.salary.view',
  `name`      VARCHAR(64) DEFAULT NULL            COMMENT '显示名称',
  `path`      VARCHAR(128) DEFAULT NULL           COMMENT '前端路由(MENU用)',
  `sort`      INT         NOT NULL DEFAULT 0,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_perm_code` (`code`),
  KEY `idx_perm_parent` (`parent_id`),
  KEY `idx_perm_type` (`perm_type`),
  CONSTRAINT `fk_perm_parent` FOREIGN KEY (`parent_id`) REFERENCES `permission` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `ck_perm_type` CHECK (`perm_type` IN ('MENU', 'ACTION', 'FIELD'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='权限项表';


-- -----------------------------------------------------------------------------
-- 14. role 角色表（`role` 在 MySQL 8 是保留字，必须加反引号）
-- -----------------------------------------------------------------------------
CREATE TABLE `role` (
  `id`         BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
  `name`       VARCHAR(64)  NOT NULL                COMMENT '角色名称',
  `code`       VARCHAR(32)  DEFAULT NULL            COMMENT '角色编码',
  `is_builtin` TINYINT      NOT NULL DEFAULT 0      COMMENT '1=内置，不可删除',
  `remark`     VARCHAR(255) DEFAULT NULL,
  `created_at` DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_role_code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='角色表';


-- -----------------------------------------------------------------------------
-- 15. user 用户表（`user` 是关键字，必须加反引号）
-- -----------------------------------------------------------------------------
CREATE TABLE `user` (
  `id`            BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
  `username`      VARCHAR(64)  DEFAULT NULL            COMMENT '登录名',
  `phone`         VARCHAR(20)  DEFAULT NULL            COMMENT '手机号(普通用户登录用)',
  `password_hash` VARCHAR(128) NOT NULL                COMMENT '密码哈希',
  `real_name`     VARCHAR(64)  DEFAULT NULL,
  `emp_id`        BIGINT       DEFAULT NULL            COMMENT '关联员工，管理员可为NULL',
  `is_admin`      TINYINT      NOT NULL DEFAULT 0      COMMENT '1=超管，绕过权限校验',
  `status`        TINYINT      NOT NULL DEFAULT 1      COMMENT '1=启用 0=停用',
  `last_login_at` DATETIME     DEFAULT NULL,
  `created_at`    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_user_username` (`username`),
  UNIQUE KEY `uk_user_phone` (`phone`),
  KEY `idx_user_emp` (`emp_id`),
  CONSTRAINT `fk_user_emp` FOREIGN KEY (`emp_id`) REFERENCES `employee` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='用户表';


-- -----------------------------------------------------------------------------
-- 16. user_role 用户-角色关联表
-- -----------------------------------------------------------------------------
CREATE TABLE `user_role` (
  `id`      BIGINT NOT NULL AUTO_INCREMENT,
  `user_id` BIGINT NOT NULL,
  `role_id` BIGINT NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_user_role` (`user_id`, `role_id`),
  KEY `idx_ur_role` (`role_id`),
  CONSTRAINT `fk_ur_user` FOREIGN KEY (`user_id`) REFERENCES `user` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_ur_role` FOREIGN KEY (`role_id`) REFERENCES `role` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='用户-角色关联表';


-- -----------------------------------------------------------------------------
-- 17. role_permission 角色-权限关联表（承载数据范围与字段态）
-- -----------------------------------------------------------------------------
-- 说明：data_scope 仅 MENU 行填，field_state 仅 FIELD 行填，两列互斥。
--       用 CHECK 直接约束互斥关系，避免应用层漏判。
-- -----------------------------------------------------------------------------
CREATE TABLE `role_permission` (
  `id`            BIGINT      NOT NULL AUTO_INCREMENT,
  `role_id`       BIGINT      NOT NULL,
  `permission_id` BIGINT      NOT NULL,
  `data_scope`    VARCHAR(16) DEFAULT NULL COMMENT 'ALL/CUSTOM/DEPT/DEPT_AND_CHILD/SELF，仅MENU',
  `field_state`   VARCHAR(16) DEFAULT NULL COMMENT 'PLAIN/MASKED/HIDDEN，仅FIELD',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_role_perm` (`role_id`, `permission_id`),
  KEY `idx_rp_perm` (`permission_id`),
  CONSTRAINT `fk_rp_role` FOREIGN KEY (`role_id`)       REFERENCES `role` (`id`)       ON DELETE CASCADE,
  CONSTRAINT `fk_rp_perm` FOREIGN KEY (`permission_id`) REFERENCES `permission` (`id`) ON DELETE CASCADE,
  CONSTRAINT `ck_rp_scope` CHECK (
    `data_scope` IS NULL OR `data_scope` IN ('ALL', 'CUSTOM', 'DEPT', 'DEPT_AND_CHILD', 'SELF')
  ),
  CONSTRAINT `ck_rp_field` CHECK (
    `field_state` IS NULL OR `field_state` IN ('PLAIN', 'MASKED', 'HIDDEN')
  ),
  CONSTRAINT `ck_rp_exclusive` CHECK (`data_scope` IS NULL OR `field_state` IS NULL)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='角色-权限关联表(含数据范围/字段态)';


-- -----------------------------------------------------------------------------
-- 18. role_dept 自定义数据范围表
-- -----------------------------------------------------------------------------
CREATE TABLE `role_dept` (
  `id`                 BIGINT NOT NULL AUTO_INCREMENT,
  `role_permission_id` BIGINT NOT NULL,
  `dept_id`            BIGINT NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_role_dept` (`role_permission_id`, `dept_id`),
  KEY `idx_rd_dept` (`dept_id`),
  CONSTRAINT `fk_rd_rp`   FOREIGN KEY (`role_permission_id`) REFERENCES `role_permission` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_rd_dept` FOREIGN KEY (`dept_id`)            REFERENCES `department` (`id`)      ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='自定义数据范围表';


-- =============================================================================
-- 五、公共域
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 19. dict 数据字典表（费率/税率/枚举，带生效期间）
-- -----------------------------------------------------------------------------
-- 用法：按 effective_from <= 账期 <= effective_to 取当期生效值。
-- 个税税率：dict_type='tax_bracket'，dict_value='下限,上限,税率,速算扣除数'
-- 飞书映射：dict_type='feishu_emp_type_map' / 'feishu_job_level_map'
--
-- 为什么 effective_from 是 NOT NULL：
--   唯一键 (dict_type, dict_key, effective_from) 依赖它。若允许 NULL，
--   MySQL 唯一索引不约束 NULL，可插入多条 (同类型, 同键, NULL) 的重复项，
--   费率就会同时命中两条，计算取哪条不确定。宁可强制填一个哨兵日期。
-- -----------------------------------------------------------------------------
CREATE TABLE `dict` (
  `id`             BIGINT       NOT NULL AUTO_INCREMENT,
  `dict_type`      VARCHAR(32)  NOT NULL COMMENT 'emp_type/si_rate_*/tax_bracket/threshold/feishu_*_map',
  `dict_key`       VARCHAR(64)  NOT NULL COMMENT '字典键，如 L1 / PERSONAL',
  `dict_value`     VARCHAR(128) NOT NULL COMMENT '字典值，费率存 0.0800',
  `effective_from` DATE         NOT NULL DEFAULT '1900-01-01' COMMENT '生效日期。未指定者统一填 1900-01-01，不可为NULL，否则唯一键失效(MySQL不约束NULL)',
  `effective_to`   DATE         DEFAULT NULL COMMENT 'NULL=至今有效',
  `sort`           INT          NOT NULL DEFAULT 0,
  `remark`         VARCHAR(255) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_dict` (`dict_type`, `dict_key`, `effective_from`),
  KEY `idx_dict_type` (`dict_type`),
  CONSTRAINT `ck_dict_range` CHECK (`effective_to` IS NULL OR `effective_to` >= `effective_from`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='数据字典表';


-- -----------------------------------------------------------------------------
-- 20. audit_log 审计日志表（只增不改不删）
-- -----------------------------------------------------------------------------
-- 说明：target_id 是多态引用，按 target_type 解释，故不建物理外键。
-- -----------------------------------------------------------------------------
CREATE TABLE `audit_log` (
  `id`          BIGINT       NOT NULL AUTO_INCREMENT,
  `user_id`     BIGINT       DEFAULT NULL,
  `action`      VARCHAR(32)  NOT NULL COMMENT 'PERM_CHANGE/FIELD_PLAIN_VIEW/EXPORT/DELETE/LOGIN_FAIL',
  `target_type` VARCHAR(32)  DEFAULT NULL COMMENT '对象类型，如 employee/role',
  `target_id`   BIGINT       DEFAULT NULL,
  `detail`      TEXT         DEFAULT NULL COMMENT '变更前后内容(JSON)',
  `ip`          VARCHAR(64)  DEFAULT NULL,
  `created_at`  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_log_user` (`user_id`),
  KEY `idx_log_action` (`action`),
  KEY `idx_log_created` (`created_at`),
  KEY `idx_log_target` (`target_type`, `target_id`),
  CONSTRAINT `fk_log_user` FOREIGN KEY (`user_id`) REFERENCES `user` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='审计日志表';


-- =============================================================================
-- 六、MySQL 无法表达、必须由应用层守住的约束
-- =============================================================================
-- 以下 4 条是数据正确性的关键，数据库层做不到，写进开发规范并用单元测试覆盖：
--
-- 1) employee 快照 与 emp_assignment 最新段 必须一致
--    任职变更时「更新 employee + 追加 emp_assignment」在同一事务内完成。
--    （可加每日校验任务：比对 employee 当前快照与每人 end_date IS NULL 的那段，不一致则告警）
--
-- 2) 每名员工最多一段 end_date IS NULL
--    MySQL 无法建"部分唯一索引"。应用层保证：追加新段前，先把旧段的 end_date 置为
--    新段 start_date - 1 天。
--
-- 3) emp_assignment 同一 emp_id 下区间不得重叠
--    MySQL 无区间约束。应用层校验：新段 [s,e) 与既有段不得相交。
--
-- 4) 每名员工进行中的项目不超过 10 个
--    以 end_period IS NULL 计数校验（正式员工与兼职同一标准）。
--
-- 5) perf_result.project_id 必须由 perf_plan.project_id 带出，不允许人工填
--    它现在唯一键的一部分。写错会导致唯一约束在错误的维度上生效。
--    建议：计算时 SELECT plan.project_id 直接写入，不从前端接收该字段。
--
-- 6) 兼职不生成 social 记录
--    核算时按 employee.emp_type='兼职' 跳过社保。若误生成，兼职人员会被扣个人社保，
--    实际到手变少，且社保台账多出不该有的人。
--
-- 另外三条口径性约束（不属于表结构，但影响正确性）：
-- 7) 工号全局唯一且不回收。离职再入职发新工号，employee 行不新建（人是同一个）。
-- 8) 金额计算一律 Decimal + ROUND_HALF_UP，禁止 float 与 Python 内置 round()。
--    见 SRS NFR-011a / NFR-011b。
-- 9) 员工类型必填校验放在应用层（DRF serializer 按 emp_type 动态设置 required），
--    不在数据库层按类型加 CHECK —— 否则调整必填规则就要改表。
--    见《数据库设计》3.6 字段必填矩阵。
-- =============================================================================


-- =============================================================================
-- 七、初始化数据（可选，建议执行）
-- =============================================================================

-- 内置四个角色
INSERT INTO `role` (`name`, `code`, `is_builtin`, `remark`) VALUES
  ('平台管理员', 'PLATFORM_ADMIN', 1, '系统最高权限，可配置所有模块'),
  ('HR 专员',   'HR_SPECIALIST',  1, '人力资源模块日常操作'),
  ('部门负责人', 'DEPT_LEADER',    1, '仅查看本部门及下级数据'),
  ('只读查看者', 'VIEWER',         1, '仅查看，不可增删改');

-- 超级管理员账号（密码需首次登录后强制修改，此处为占位哈希）
-- INSERT INTO `user` (`username`, `password_hash`, `real_name`, `is_admin`, `status`)
-- VALUES ('admin', '<argon2-or-pbkdf2-hash>', '系统管理员', 1, 1);

-- 员工类型字典（固定四项，不可增删；见 SRS FR-HR-018）
-- 注意：「已离职」刻意不在此列。离职是状态，由 employee.leave_date 派生，
--       不作为 employee.emp_type 的取值，避免"类型说已离职但离职日期为空"的脏数据。
INSERT INTO `dict` (`dict_type`, `dict_key`, `dict_value`, `sort`) VALUES
  ('emp_type', '1', '正式员工', 1),
  ('emp_type', '2', '试用期',   2),
  ('emp_type', '3', '实习生',   3),
  ('emp_type', '4', '兼职',     4);

-- 社保费率示例（占位值，上线前按当地社保局实际费率替换）
INSERT INTO `dict` (`dict_type`, `dict_key`, `dict_value`, `effective_from`, `remark`) VALUES
  ('si_rate_pension', 'PERSONAL', '0.0800', '2026-01-01', '个人养老 8%'),
  ('si_rate_pension', 'COMPANY',  '0.1600', '2026-01-01', '单位养老 16%'),
  ('si_rate_medical', 'PERSONAL', '0.0200', '2026-01-01', '个人医疗 2%'),
  ('si_rate_medical', 'COMPANY',  '0.0800', '2026-01-01', '单位医疗 8%'),
  ('si_rate_unemp',   'PERSONAL', '0.0050', '2026-01-01', '个人失业 0.5%'),
  ('si_rate_unemp',   'COMPANY',  '0.0050', '2026-01-01', '单位失业 0.5%'),
  ('threshold',       'MONTHLY',  '5000',   '2026-01-01', '个税起征点 5000 元/月');


-- =============================================================================
-- 八、建表结果自检
-- =============================================================================
-- 期望：20 张表
-- SELECT COUNT(*) AS table_count FROM information_schema.tables
--   WHERE table_schema = 'mboss_hr';
--
-- 检查外键是否全部建成：
-- SELECT table_name, constraint_name, referenced_table_name
--   FROM information_schema.key_column_usage
--   WHERE table_schema = 'mboss_hr' AND referenced_table_name IS NOT NULL
--   ORDER BY table_name;
-- =============================================================================
