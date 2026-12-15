# 后端 API 规范

## 项目期间看板

`GET /api/pm/monthly-metrics/progress/` 和 `GET /api/pm/revenue-board/progress/` 接受 `period_month`、`end_month` 及原看板的部门、品牌筛选，收入另支持项目状态。单次最多 24 个自然月。实绩、有效目标和项目历史属性分别校验读取权限。返回本期、同项目上一等长期间、逐月指标和缺实绩或缺目标的项目月数。未确认目标及缺依据的实绩不参与达成率。

`GET /api/pm/month-results/ranking/` 另支持 `grade_code`；传 `__ungraded__` 可查未分级。分页仅影响品牌行，期间总额和排名使用相同范围内的全部已确认结果。月结来源待重算时，仅披露已可核金额小计和待核项目数。每个明细的原单链接及历史属性随字段权限裁剪。

## 直播业绩当班登记与交接

以下路径均以 `/api/pm/self-gsv/duty/` 开头，沿用已登录会话、CSRF 和个人登记的字段权限。

| 方法与相对路径 | 调用约定 |
| --- | --- |
| `GET ./` | 按 `month=YYYY-MM` 返回当前当班任务、临时顶班选项、本人月台账和运营待办。传入 `shift_id` 可定位该排班。`entry=1` 供工作台和排班快捷入口轻量查询。任务标识、可核对版本和候选交接对象取自服务端。 |
| `POST recognize/` | 上传当前任务的截图，候选按罗盘原指标分别返回。数字不可靠时对应候选为空，客户端允许手填。 |
| `POST readings/` | 表单含 `task_key`、`side`、带时区的 `at`、`metric`、十进制 `amount`、`expected_revision`。首次登记附图；交接附 `peer_key`。更正提交说明与当前版号。 |
| `POST readings/{id}/ack/` | 另一名员工提交 `expected_revision` 和 `decision`，值为 `confirm` 或 `dispute`。差异必须有说明。 |
| `POST review/` | 运营提交 `task_key`、同场已确认的 `participant_id` 和起止两个版号。被更正的凭据须重新核对、核准。 |
| `GET readings/{id}/image/` | 每次请求校验与该版本的关联和查看权限，返回受保护的图片。 |

累计支付金额保留原指标标签，单位为元。数值相同而指标不同仍无法配对。台账按当前有效的起止读数计算待核差额；正式工资继续从原有 GSV 及实播时薪流程取数。

## 个人 GSV 登记和复核

以下接口位于 `/api/pm/self-gsv/`。金额以元表示，最多六位小数。业务月使用实播场次的业务日。

| 操作 | 请求与结果 |
| --- | --- |
| 查本人记录 | `GET ?month=YYYY-MM&mode=self` 返回本人实际参与段、登记版次、截图读取地址、本人已提交及已复核月累计。 |
| 保存或提交 | 向 `{participant_id}/` 发 multipart POST，传 `expected_revision`、`before`、`after`、`submit`（0 待补、1 提交），图片字段为 `screenshot`、`screenshot_after`。提交需两项读数及至少一张有效截图，可沿用原版截图。首次版次传 0。 |
| 识别当前截图 | 向 `{participant_id}/recognize/` 发 multipart POST。新选图传一个 `screenshot` 文件；已留存原图传 `expected_revision` 和 `slot`（`screenshot` 或 `screenshot_after`）。返回 `{"candidates":["23500.5"]}` 一类十进制元金额，缺少明确匹配时为空数组。识别不创建登记、归因或工资记录。留存版本变化返回 409，图片无法识别返回 422，本机引擎不可用返回 503。 |
| 查待复核、确认 | `GET ?month=YYYY-MM&mode=review` 查获授权的其他员工待复核记录。向 `{participant_id}/review/` 发 JSON POST，传登记版次 `expected_revision`、预览的 `review_token`。跨多个经营区间时另传 `portions`，逐项含 `interval_id`、`amount`。版本已改变时返回 409，重新读取后核对。 |
| 读截图 | 通过该版返回的受保护地址 GET 获取 PNG 或 JPEG。业务版本与图片原件同事务入库，数据库快照包含旧版原件。 |

## 项目角色自定义提成

所列路径均在 `/api/hr/` 下。项目列表和规则列表沿用平台分页。项目、成员、来源金额和方案字段分别执行已有资源授权。

| 操作 | 请求与结果 |
| --- | --- |
| 选择项目、读取规则 | `GET custom-commission-rules/project-options/` 返回可读项目。`GET custom-commission-rules/?project_id=…` 返回方案、来源目录和编辑权限。可选 `period_month=YYYY-MM`，逐行返回 `month_status`（CURRENT 当月适用、FUTURE 待生效、HISTORICAL 历史、DRAFT 草稿）及 `can_review_month`。当月版本与正式核算共用解析口径，覆盖分页外的版本。 |
| 选择当月核算人员 | `GET custom-commission-rules/{id}/review-members/` 必须传 `project_id`、`role_code`、`period_month`。服务端重新核对该版本及经办权限，返回项目名、方案名和可办理的人员。正式月核算仍需再次核对实际来源。 |
| 样例试算 | `POST custom-commission-rules/trial/` 传项目、配置、样例值，可带样例领取人。返回金额、计算明细与模拟分配。 |
| 保存及发布 | `POST custom-commission-rules/` 保存草稿。更新时带草稿编号和当前 `revision`。`POST custom-commission-rules/{id}/publish/` 传项目与修订号。同项目、角色和生效月只能发布一个版本。 |
| 月度核算 | `GET custom-commission/month-review/` 传 `member_id` 和 `period_month` 读取可办字段。`POST` 同一路径预览实际来源，选结款时补 `settlement_feedback_id` 和 `coverage_note`。从指定版进入时同时携带 `expected_rule_id`，版本已变须重新选择。确认时回传预览的 `version`，更正补 `reason`。成功返回 204，重读可回查绩效编号。 |

按项目、角色、业务月及领取范围识别同一笔提成。月度确认在同一事务中校验当月原单、锁定领取范围、记录各人分额并生成绩效。工资明细仅在有相关读权时附带提成项目、角色、方案及版本。

## 主播人工分摊

`POST /api/pm/labor-shares/live-review/` 接收 `cost_id`，返回所属月、成本金额、项目明细、秒数、尾差、依据摘要和当前版本。预览不写入业务数据。`POST /api/pm/labor-shares/live-confirm/` 提交同一成本、`basis` 和 `prior_batch_id`（首版为 null）。实播尾差用 `remainder_project_id` 指定承担项目。零实播人工核对须提交 `decision`（ALLOCATE 或 DEFER）及 `change_reason`，更正也须填原因。确认成功返回 204。来源或范围变化须重新预览，相同请求重送沿用原版。既有 `POST /api/pm/labor-shares/` 继续支持凭编号按确认实播办理。

## 财务项目人工成本

`GET /api/finance/project-labor/?period_month=YYYY-MM` 返回当月可见的已确认月结，按项目去重取最新版。`page` 和 `page_size` 只改变明细。`totals` 跨页汇总，两位小数字符串分别表示元和百分数。缺数或来源待复核时对应金额为 `null`，分母为零时占比为 `null`，无确认项目时合计为空对象。

## 报销明细录入与合计

新建报销单及编辑草稿以 `lines[].amount` 的正数十进制文本提交，最多两位小数。服务端独立计算 `total_amount`。草稿和退回单的列表与详情只对能完整读取原单、能编辑全部来源项目的账号返回 `edit` 动作。保存时重新检查当时的版本、全部原行和目标项目。

费用报销的创建和草稿编辑均在 `lines[]` 中提交 `category_code` 和 `subcategory_code`。二级科目新增四个值，其含义及历史编码见[费用报销单录入字典](system-planning/15-费用报销单录入字段字典.md)。详情、签审快照和付款历史按各自字段权限返回原行编码。

## 报销终审付款选行

`GET /api/finance/reimbursements/{id}/payable-lines/` 返回当前终审快照的费用行及 `action_version`。每行包含 `approved_line_no`、`subcategory`、`description` 和两位小数的字符串 `approved_amount`。具备完整付款金额读权时另返 `paid_amount`、`remaining_amount`，结清行的余额为 `0.00`。金额缺失表示权限受限。

分次付款继续提交到原 `pay_line/` 动作，携带本次行号、实付金额、日期、科目、凭据号、请求标识和所查版本。提交时锁定单据校验最新版本及余额。

## 品牌对账确认月 GSV

`GET /api/pm/projects/{id}/brand-statements/?period_month=YYYY-MM` 查询归属月的有效版、可见金额和办理能力。获准写入时返回 `baseline`。向同一地址的 `register/` 提交 `statement_month`、`statement_amount`、`statement_reference`、`statement_received`、`statement_baseline` 和 Idempotency-Key，成功返回 204。金额允许零及六位小数，收单日可跨月。更正须有可区分的账单号或版本。相同请求重送沿用原记录，基线变化后需重新查询。

## HR 组织部门层级

`GET /api/hr/departments/?hierarchy=1` 在原分页列表上按可读范围补充直接上级名称 `parent_name`、从根起算的整数级别 `hierarchy_level`。无法确认祖先链时省略级别。创建表单使用 `hierarchy=create`，另返回每个候选的 `can_create_child` 和 `capabilities.can_create_root`。不传参数时继续返回原部门目录。写入仍使用现有的创建或调整上级接口，部门级别由上下级关系得出。

新建部门（`POST /api/hr/departments/`、`POST /api/org/departments/`）和岗位（`POST /api/hr/positions/`）时，Web 不提交 `code`。部门名称 `name` 必填，上级 `parent_id` 按授权选填；岗位必填 `department_id` 和 `name`。部门共用全局 D 流水，岗位在所属部门内使用 P 流水，均从 0001 起、最少四位。流水与主档同事务保存，不回收已下发的自动编号。旧客户端显式提交编码时保留已有校验及字段写权要求。部门修改只接受省略编码或回传原值。自动分配不额外授予编码字段的读写权限。

## 报销日人员选择

`GET /api/finance/reimbursements/applicants/` 接收单值 `department_id`、`reimbursement_date`（YYYY-MM-DD）与标准分页参数。先按已启用部门、业务日的有效任用及任职范围过滤，再分页。候选返回 `employee_id`，按权限附 `full_name`、当次 `employee_no`。无匹配返回空页，日期或参数格式无效返回 400，权限不足返回 403。报销单列表与详情按独立字段权限返回 `applicant_name_snapshot`、`department_name_snapshot`。这两项由服务端首次登记时保存。

## HR 月度出勤查询

`GET /api/hr/attendance-months/` 支持 `period_month`、姓名关键词 `employee_name`、完整工号 `employee_no`。`work_state=pending_actual` 查实际数为空的末版待补记录，`pending_confirmation` 查实际数已填的末版草稿。省略办理进度时可查历史版本。返回的 `filter_fields` 是该账号能使用的筛选项。条件在分页前应用，任职候选接口仍按月份查询。

办理进度只包含已匹配任用的出勤。未匹配任用的旧导入可在全部记录中核对。

## 场次高阶指标来源

从 `/api/pm/live-sessions/{id}/` 进入。`GET funnel-sources/` 分页返回该实播版本的来源概况和登记能力，`GET funnel-sources/{source_id}/` 返回原始行、原单位、归一化值、所用定义和更正依据。高阶来源与普通经营读数单独保存。

`POST funnel-sources/` 提交来源编号、来源版本、依据、带时区的读取时间及 1～50 行原表数据。每行可选 `metric_definition_id` 和标准值。更正须附同场来源的 `supersedes_id` 和原因。相同来源版本及内容重送沿用原记录。原表可先待映射，已有可采用的标准值后由有权人员调用 `POST funnel-sources/{source_id}/confirm/` 确认。同名来源编号可在不同场次分别登记。

`GET funnel-definitions/` 分页返回可选全局定义及创建能力，`POST funnel-definitions/` 登记具名口径版本、类型、单位及说明。原实播被更正后可回看旧场次来源，新增、更正和确认须选择当前实播。

## 工资试算的计薪任职

`GET /api/hr/payroll-runs/assignments/?period_month=YYYY-MM` 返回标准分页。每条候选的 `id` 是任职编号，姓名、当次工号、岗位和起任日期按花名册字段权限返回。筛选使用的任用日期须可明读，且该部门的工资试算允许填写任职和月份。缺少可选奖扣字段的写权限也能办理基本试算。

`POST /api/hr/payroll-runs/` 沿用月首日期和任职编号。服务端重新核对计薪起日和确认出勤，月中再入职须使用对应任用的工号及来源。


## 工资试算绩效候选

`GET /api/hr/payroll-runs/performance-choices/?assignment_id=…&period_month=YYYY-MM` 按工资月份与计薪任职列当前已确认的可选绩效。`GET /api/hr/payroll-runs/{id}/performance-choices/` 以原工资的月份和任职查更正候选。两处均核对工资办理权限及原绩效范围。绩效类别、版本、金额和项目名按对应字段授权展示。

## 工资奖扣原单

`GET/POST /api/hr/wage-entries/` 查询、登记工资级手工奖扣。提交工资月首、计薪任职、奖扣类型、正数金额、原单行号和依据。`REWARD` 为奖励，`PENALTY` 为扣罚，`OTHER_PENALTY` 为其他扣罚。后两类在工资中采用负金额，列表保留原类型。按任用及稳定原单行号防重。

`GET assignments/?period_month=YYYY-MM` 在花名册和登记授权范围内选当月计薪起日的任职。`POST {id}/confirm/` 确认，`POST {id}/revise/` 对同一原单追加更正草稿。应发确认后，普通调整走原工资补差。`GET choices/?assignment_id=…&period_month=YYYY-MM` 返回该任用当月可读的当前确认原单，排除已用于有效应发的记录。工资试算继续用 `adjustment_ids` 显式选择。工资详情在工资明细和原奖扣字段均授权时回显原单行号及依据。


## 确认工资的加项与减项

`GET /api/hr/payroll/{id}/` 在同一张确认工资的应发金额及工资明细均获明文授权时返回 `gross_composition`。其中 `items` 按冻结明细的工资项目列出 `category_code`、`additions` 和 `deductions`，外层同名金额为本单两列合计。金额为两位小数字符串，减项以正数展示。加项减去减项等于本单 `gross_amount`。个人实扣社保与个税沿用各自的实发字段和授权。


## 项目人工分摊明细

`GET /api/pm/labor-shares/` 的 `personnel_group_code` 和 `method_code` 来自确认批次。`numerator`、`denominator` 为十进制字符串或空值，单位由同一行的分摊方式确定。`project_name` 表示当前档案名称，要求分摊行字段及对应项目名称均获准读取。原成本版本、分摊批次及金额可分别授权。

`POST /api/pm/labor-shares/count-review/` 接收成本单、人员分类及所选部门，返回本月项目、期间、依据指纹和前版批次。`count-confirm/` 重新检查授权和依据，按完整项目集合办理。月中变动的 `lines` 每行需指定金额，各行合计等于人员成本。整月均分出现尾差时，`tail_count` 指示需选多少个项目，`cent_projects` 传互异的项目编号，每个项目调整一分钱。

`projects[].periods` 采用含起点、不含终点的期间。项目岗位取成员任期与项目起止日期在成本月内的交集。部门经理取所选部门的存续版本与项目起止日期在成本月内的交集，保留时区。项目结束日仍有效，当月没有重合期间的项目不计入分母。

## 项目月报退款率

`GET /api/pm/monthly-metrics/` 每个项目月份返回最新确认版，`GET /api/pm/monthly-metrics/{id}/` 可读取获准查看的历史确认版。`implied_refund_rate` 是十进制比例字符串，八位小数，例如 `0.20000000` 表示 20%。金额与 GSV 依据齐备、来源有效、GMV 大于零且 GSV 介于零和 GMV 时才计算。无结果返回 null，脱敏值依字段契约返回。月报写入服务保留首次来源键与原确认版本。

## 项目收入看板

`GET /api/pm/revenue-board/` 支持 `period_month`、`end_month`（YYYY-MM，含首末月，最多 24 个月）、`department_name`、`project_name`、`project_status`（ONGOING / ENDED）和分页。按授权范围返回 `filter_fields` 和结算行。可明读金额时，`summary` 返回总收入、月均、月数、原单数和待核行数。缺额或重复原单时汇总金额为 null，确认零额为字符串 0.00；空范围的原单数为零。每个原单可从既有财务详情接口回查。

## 主播数据查询

`GET /api/pm/host-report/` 接受 `start_date`、`end_date`（业务日期，含首末日）、`employee_id`、`employee_name`、`department_name`、`project_name`、`employment_type` 和标准分页参数。默认区间为本月一日至今天。项目及部门名称匹配沿用确认场次的项目版本。主播姓名来自具备查看权限的人事档案。用工类型按业务日的 HR 任职编码精确匹配。结果按员工编号分页，每位主播的实播时长取命中参与段时间并集，单位小时、保留两位小数。响应包含 `filter_fields`，未授权的条件在后端拒绝。

- `order=hourly_gmv` 返回 `personal_gmv`、`hourly_gmv`、`hourly_rank`、`coverage`。按当前、确认、范围获准的个人成交原单汇总，除以精确参播小时。参播归因完整且无时段冲突的主播在所选期间、项目、部门、用工范围内按两位小数密集排名，零成交可入榜。姓名或员工编号在排名之后过滤，保留原名次，再分页。缺依据为 `INCOMPLETE`，时段重叠为 `OVERLAP`，金额和排名留空。`can_rank` 需要报表指标、个人归因 GMV 和经营区间相应字段均可明读。登记/更正个人归因时可传 `personal_gmv`；来源依据必填，确认时校验全区间主播归因额。
- `employment_group` 可取 `FULL_TIME`、`PART_TIME`、`PENDING`、`UNKNOWN`。正式员工及兼职沿用业务日任职。试用与实习按当时任职及项目所属部门查最新具名核验记录；缺记录保留待核。任职缺失、不可见或不唯一保留为未知。用工原始材料和版本只有明读权限齐备时随 `work_type_evidence` 返回。
- `POST /api/pm/host-report/participants/{id}/verify-employment/` 接受 `employment_group`（全职或兼职）、`work_type_evidence`（1 至 255 字材料索引）和整数 `expected_revision_no`（首次为 0）。除报表核验动作及该动作的写字段权限外，还需可见参播原单和历史任职。后端锁定任职并校验当前版本，追加留存经办人、时间、材料及类别。旧版本提交返回 400，客户端须重新查询。

外部名次的基路径为 `/api/pm/host-external-ranks/`，使用独立资源 `pm.host_external_rank`。

- 列表 GET 传完整的 `start` 和 `end` 以匹配来源统计期间，支持 `project_name`、`history=1` 和标准分页。GET `{id}/` 查看获准的原始名次。GET `{id}/file/` 要求本版次的下载与原件明文权限。
- GET `options/` 返回可录入的品牌项目、已启用数据来源。附 `project_id`、`start`、`end` 可查该期间匹配的主播编号。
- POST `preview/` 以 multipart 提交 `project_id`、`source_code`、`metric`、`period_start`、`period_end`、`file` 和可选 `reason`，返回员工及名次、预计版次和预检令牌。POST `confirm/` 重发相同内容并附 `token`，返回 `id`、`revision`、`created`。更正须附依据，文件或版本变化后重新预检。项目、榜单权限与主播关系在确认时复核。

## 排班列表查询

`GET /api/pm/shifts/` 支持 `project_name`、`employee_name` 模糊匹配、`business_date` 单日、可选 `end_date` 和 `status_code`（DRAFT、PUBLISHED、CANCELLED）。日期使用 YYYY-MM-DD，区间含首尾。条件取交集，按班次去重后分页。`filter_fields` 返回当前账号可用的条件，`project_name` 仅随可见项目关系返回。无权筛选返回 403，未知、重复或非法参数返回 400。


## 经营数据本人范围

`GET /api/pm/violations/` 和 `GET /api/pm/violations/{id}/` 返回明确关联排班的违规原单。次数为正整数，原单未记录时为 null。按发生时间及编号倒序分页；等级、次数、实际处理及依据分别裁剪。详情沿用同一范围。

`GET /api/pm/shifts/` 的本人范围取班次里的主播、场控。`live-sessions/`、`live-intervals/` 仅通过原单的来源排班确定场控，`participants/`、`attributions/` 以实际主播的员工账号判定本人。四类实播台账支持 `GET /api/pm/{台账路径}/{id}/` 查详情。列表先按范围分页，详情和每个字段按当前权限回查。

权限目录 `GET /api/rbac/permissions/` 为每个动作提供 `allowed_scopes`。上述五类经营资源的 `SELF` 仅适用于查看，其他动作由服务端独立核对。部署顺序见迁移 `rbac.0005`。

## 项目管理关系

`GET /api/pm/projects/{id}/management/` 按 `effective_on`（默认北京时间当天）、`page`、`page_size` 返回当日项目经理、项目负责人及该经理可见的分管项目。负责人字段随 `pm.project.leader_id` 读权返回，姓名另受花名册授权。旧日期只读。

设置项目经理复用 `POST /api/pm/members/`，提交 `project_id`、`employee_id`、`role_code=PROJECT_MANAGER` 和 `valid_from`。更换用 `POST /api/pm/members/{id}/replace/` 指定后继员工、生效日期和原因。负责人仍由 `POST /api/pm/projects/{id}/roster/` 连同完整主播名单换任。各期间含开始日，到结束边界前一天有效。

## 项目转部门

`GET /api/pm/projects/{id}/department-transfers/` 按页读取记录，`active` 可为待复核或已批准待生效；`actions` 表示当前账号能办的动作。项目经理向其下的 `propose_transfer/` 提交 `expected_revision_no`、`target_department_id`、`transfer_effective_on`（YYYY-MM-DD）、`transfer_reason`，携带 `Idempotency-Key`。复核人向 `approve_transfer/` 或 `reject_transfer/` 提交 `transfer_id`；驳回还需 `transfer_review_note`。成功返回 204。

同项目同时最多一笔待复核或待生效提报。日期按北京时间取业务日。复核通过后，已经到期的立即应用，未来日期保留批准记录，届时在业务读写前应用。转入部门停用或项目结束等变化可在记录中查看。旧单与新归属各自使用相应快照。

## 项目健康灯

`GET /api/pm/projects/{id}/health/` 支持标准分页，返回项目当前值、当前待审提报、历史记录和可办动作。在该路径下 POST `propose_health/`，传当前 `expected_revision_no`、`proposed_health_code`（GREEN、YELLOW、RED）、必填的 `health_reason` 和请求头 `Idempotency-Key`。POST `approve_health/` 或 `reject_health/` 均传 `health_request_id`，驳回另填 `health_review_note`。成功返回 204。相同提报或复核可安全重试。通过时同时写复核记录和项目生效版本。

**HR 手工绩效调整**　`GET /api/hr/performance-adjustments/results/?business_month=YYYY-MM` 按登记权、可明读的复核字段与历史计薪部门返回当月有效确认版。列表和登记使用 `/api/hr/performance-adjustments/`，登记须带幂等标识并提交 `result_id`、有符号的两位金额 `amount` 和 `reason`。另一有权账号以空请求体提交 `POST /api/hr/performance-adjustments/{id}/confirm/`。列表中 `business_month` 为原绩效月，`period_month` 为确认后的发放月。

调整列表返回 `filter_fields`。可组合提交 `business_month`、`period_month`（均为 `YYYY-MM`）、`employee_name`（部分姓名）和 `status_code`（`DRAFT` 或 `CONFIRMED`）。草稿的发放月为空。服务按原属部门和筛选条件计算条数并分页，每个条件要求同名字段在整个可查范围明文可读。

`GET /api/hr/payroll/{id}/` 中的可选数组 `adopted_performance_adjustments` 按工资行号排列。每项返回 `line_no`、调整单 `id` 及获准的原单字段。仅在工资行及工资月可明读、该行实际采用的已确认原单可见时返回。原金额与有符号增减额分别受调整单字段授权。


## 项目月度扣罚

`GET /api/pm/projects/{id}/penalties/?penalty_month=YYYY-MM` 返回字段授权范围内的三项金额、扣罚依据与可办理状态。可办理时携带 `penalty_version`，它标识当前采用的来源。`POST /api/pm/projects/{id}/penalties/register/` 须带 `Idempotency-Key`，提交业务月、基线、非负十进制金额 `project_penalty` 和依据 `penalty_reference`。成功返回 204，旧基线或同键异内容返回 400。

## 项目月度销售费用

`GET /api/pm/projects/{id}/sales-expenses/` 接受 `expense_month=YYYY-MM` 和通用分页，默认当月。返回部门经理最近一次填报金额（十进制字符串或空）、分页手工历史和可办理状态。依据和版本分别按查看权裁剪。

`POST /api/pm/projects/{id}/sales-expenses/register/` 接受业务月、非负元金额 `sales_expense`、登记依据 `sales_reference` 和手工填报版本 `expense_version`。提交需要幂等键，成功返回 204。当前项目与填报原部门的权限、项目当前部门经理身份在锁内复核。首次填报建第 1 版，每次更正增加一版。

## 项目月结费用核对

`GET /api/pm/close-reviews/{项目版本编号}/?period_month=YYYY-MM` 返回业务月内该项目适用版本的核对单。收入、人工、费用、可办动作和写字段按当前权限返回。费用依据明文时，`expense_lines` 逐行提供来源编号、单号、行号、费用科目、直接或共享归属、本项目金额及付款依据。可读的财务固定用途以 `fixed_field` 返回。

`POST /api/pm/close-reviews/{项目版本编号}/preview/` 接收 `period_month`、`source_digest`、`sales_treatment` 及按用途选择的费用编号列表，返回 `amounts`。金额以两位小数字符串表示，键与月结结果字段一致，按明文权限裁剪。调用仅产生读取审计，来源变化或分类不完整时返回 400。核对单详情的 `can_preview_amounts` 表示能否使用试算。

`POST /api/pm/close-reviews/{项目版本编号}/close_month/` 沿用原字段。各费用编号在主营、管理、销售三个列表中合计只能出现一次，所有当月费用都须有用途。来源版本变化、财务已定类的付款被改作其他用途或缺行时返回 400。确认后从项目月结版本详情的 `sections` 核对按科目汇总的直接、共享及合计金额。


## 项目收入约定

`GET /api/pm/projects/{id}/income-plan/` 可选 `effective_on=YYYY-MM-DD`。返回所选日适用的合同开票税率字符串、该业务月的预计回款日期及可办动作。已授权但未登记的值为 `null`。编辑者随相应动作收到 `terms_version` 或 `month_version`，首次无记录为 0。

`GET /api/finance/project-income/{项目主键}/invoice-basis/?period_month=YYYY-MM` 仅支持单个业务月。返回业务月、月末回款截至日、按权限裁剪的 `amounts_and_status`，以及获准访问的经营原单和有效合同段。合同段起止日均含当天，佣金率按百分数字符串返回，缺数为 `null`，明确约定零值时保留零。该接口只读。

在同一项目下分别 `POST invoice_terms/`、`POST collection_plan/`。两者均传 `effective_on`、整数 `plan_version` 和 `change_reason`。前者另传字符串 `invoice_tax_rate`，可选 `0.06` 或 `0.01`。后者另传 `expected_collection_on` 日期，可跨业务月。成功返回 204。旧版本、无效税率或该月已有待办财务输入时返回 400，重新查询后按新版本办理。

`POST /api/pm/projects/{id}/settlement_terms/` 接受同样的日期、版本和依据，另传十进制字符串 `settlement_rate`（5% 传 `"0.05"`）及元金额 `base_service_fee`。成功返回 204。旧版本和负数返回 400。佣金、税率及未来已生效或约定的条款按原版本保留。

收入约定 GET 按权限返回上述两项合同值。可核对整月时，`settlement_preview` 含 `status=READY`、两位小数的 `amount`、来源月 `gsv_month` 和原精度的 `gsv`。其余状态只返回原因代码。读取实时预估不生成财务单据。

## 员工手机号开户

`POST /api/core/accounts/` 的 `username` 是唯一登录标识。`login_kind=MOBILE` 时填 11 位中国大陆手机号，`NAMED` 或省略时按用户名创建。两种方式共用密码强度、首次改密和单独分配角色的流程。`PATCH /api/core/accounts/{id}/` 更改手机号仍校验原类型，换号撤销旧会话。登录请求继续提交 `username` 和 `password`。账号控制面的响应包含 `login_kind`。

账号管理的查找使用 `POST /api/core/accounts/search/?page=1&page_size=20`，将 `query` 放在请求体，可按登录名或显示名称筛选，精确登录名排第一。该接口沿用账号控制面权限。

## 员工登录账号绑定候选

`GET /api/hr/employees/{任职ID}/bind_account/options/` 返回该员工的当前绑定及可用账号分页。传 `q` 按登录名或显示名称匹配，最多 64 个字符。无搜索词只读当前绑定。候选行只含编号、登录名和显示名称，已绑定或停用账号不进入候选。解除页面通过对应的 `unbind_account/options/` 读取原账号，原账号停用后仍可解除。

`POST` 继续使用同一任职的 `bind_account/`、`unbind_account/`。首次绑定提交 `account_id`，更换时同时提交已核对的 `expected_account_id`，解除时只提交后者。并发变更时须重新核对。候选返回私有、禁止缓存的响应。

## 项目人员业绩查询

`GET /api/hr/achievements/` 要求 `period_month=YYYY-MM`，可组合 `project_id` 和标准分页参数。`position_id` 精确选择岗位档案，`position_name` 精确匹配任职当时的名称，两项互斥。岗位筛选和分页都在项目内排名之后执行。

`GET /api/hr/achievements/options/projects/` 返回可见项目以及 `can_filter_position`、`can_filter_position_name`。`options/positions/` 返回可用岗位目录。`options/position-names/` 接收 `period_month`、可选 `project_id` 和分页参数，按名称排序并返回去重后的字符串。名称来自授权范围内当月有实际期间交集的成员与任职。

## 项目月 GMV 筛选

`GET /api/pm/monthly-metrics/` 可传 `project_name`、`department_name`、`period_month`、`end_month` 和标准分页参数。名称按月报快照匹配；月份用 `YYYY-MM`，区间含起止两月，只填起月查询该月。`filter_fields` 列出当前可用条件。`gmv_page_total` 仅在本页非空且各行 `total_gmv` 都是明文金额时返回，保留六位小数。草稿、过期版本和待复核来源沿用原月报规则。

`filter_totals` 按相同条件汇总全部可见月报。`total_gmv` 与 `final_gsv` 独立返回六位小数的元金额。该项在全体结果可明读但有来源缺失或未核对时返回 `null`，有不可读金额时省略该键。无匹配行时返回空对象。翻页保留原筛选条件。
同一次查询的行数、明细和汇总采用同一批确认版本。读数期间有新版获确认时，下次查询可见新版。

## 经营费用补录

`/api/finance/manual-expenses/` 提供列表及登记，详情追加 `{id}/`。列表的 `filter_fields` 表示可用的月份筛选，`period_month=YYYY-MM` 按各版费用月查询。`capabilities.expense_bearers` 列出可登记的去向。

登记提交 `entity_name`、`voucher_no`、正整数 `voucher_line`、月首日期 `period_month`、`expense_subject`、十进制金额 `amount`、`bearer_code`、`source_reference` 和唯一 `request_key`。项目承担提交 `project_id`，部门承担提交 `department_id`。公司及待核归属由全范围经办人办理。行操作 `confirm/`、`revise/` 携带本行 `action_version` 及新的请求键，更正另交完整费用事实与 `correction_reason`。同键同内容重送复用结果。初次登记及每次更正保存草稿，从最新草稿确认。

## 财务回填工资个税

`POST /api/hr/payroll-runs/{工资记录ID}/register_tax/` 要求本行的 `register_tax` 权限及 `tax_amount`、`source_record_key` 写权限。财务反馈绑定本次已确认应发指纹，相同来源与内容可重送。`GET /api/hr/payroll-runs/` 按独立字段授权返回 `tax_amount`、`tax_input_id`。税额获准明文时，尚未收到反馈返回 `null`，已反馈零税额返回 `"0.00"`；确认实发后两字段取实际采用的同一回执。

## 工资详情的个人收入日历

工资详情返回 `income_calendar.period_month` 时可使用 `GET /api/hr/payroll/{pk}/income-calendar/`。可选 `period_month=YYYY-MM`、`page` 和 `page_size`。省略月份使用起点工资所属月。身份仅从获准访问的有效工资单解析，返回所选月、分页工资行和各币种可见合计。同月每笔独立授权，金额、工号及批次等字段按权限投影。

花名册详情返回 `income_calendar` 时，使用其中的 `assignment_id` 请求 `GET /api/hr/employees/{assignment_id}/income-calendar/`。日期按工资月指定，省略时取北京时间当前月。分页及金额结构同工资详情日历。每次查询核对档案的员工标识明文权及工资权限，以稳定员工身份读取各工资单；没有可见的有效实发版本返回空列表和空合计。

## 工资结果的综合收入与实发

`GET /api/hr/payroll/` 的 `gross_amount` 是本笔已确认应发，`net_amount` 是同笔确认实发。两项分别按原字段权限返回十进制字符串、脱敏占位或省略字段。按 `project_id` 查询时，`employee_month_gross` 和 `employee_month_net` 分别合计同员工、同月、同币种的有效可见工资单，覆盖分页。某项来源金额被遮盖时，该项合计也遮盖。详情沿用 `personal_social_amount` 和 `tax_amount` 核对从应发到实发的扣款。

## 工资结果的薪资构成

`GET /api/hr/payroll/{工资记录ID}/` 可按工资行号返回 `adopted_wages`。每段包含原工资标准编号、版本、原始分项及计入方式、按出勤及全额计入的本段核定值、该段应发。金额是十进制字符串。分段日期左闭右开，工资期间不可读时返回空值。可读原出勤记录及相应字段时，`attendance` 展示本段冻结的应出勤量、计薪量和单位。旧输入缺少推算依据时保留空值。无可读来源或只有补差时，省略整个数组。

## 工资结果的社保来源

`GET /api/hr/payroll/{工资记录ID}/` 在工资与社保两侧授权通过时附带 `adopted_social_bill`。该对象返回所用账单的 `id`、`version`、`month`、依据、缴费基数、个人和单位合计，以及原账单存在的险种行。金额为十进制字符串，未登记为 `null`。本笔实际扣款仍见 `personal_social_amount`。来源无权时省略整个对象，列表不返回来源明细。详情响应仅供本次读取。

## 工资与社保 Excel

`/api/hr/payroll-import/{wage|social}/` 下的 `template/` 用 GET 下载空模板，`preflight/` 用 POST 提交 `source_record_key`、base64 的 `workbook_data`，`commit/` 还须提交预检返回的 `preview_token`。报告按物理行返回 `line`、工号、状态和错误消息。社保预检返回个人与单位两方合计。`committed=true` 表示整批登记完成。

通过当前行权限、字段及业务校验后返回 `rows[].review`。工资含 `valid_from`、`valid_to`（不含当日）、`total` 和 `items`（名称、出勤口径、金额）。社保含 `period_month`、可空的 `contribution_base` 和按险种配对的个人及单位金额，原有行级两方合计保留。金额为两位小数字符串。更正行附 `previous_version`、`reason`，错误行省略 `review`。

整批成功时每行附 `origin`（`assignment_id`、已保存的 `id`、`version`）。重送返回实际沿用的同一版本。工资标准与人月社保账单的既有 GET 列表可传 `source_id` 只读指定原单。社保还须传 `month`。目标不在本人获准查询集合时返回空列表。原单的确认动作复用个人详情接口并重新授权。

`GET /api/hr/employees/{任职ID}/social-bills/?month=YYYY-MM` 分页返回可见的人月账单。`POST .../social-bills/{版本ID}/confirm/` 以空对象确认，经办人可以按月核回版本、账单依据、缴费基数、分项及合计。

同一人月路径接受 `POST` 手工登记，成功返回 204。请求使用 `Idempotency-Key`，必填 `month`、`reference` 及 `amounts`。后者按 `PERSONAL`、`EMPLOYER` 各传 `PENSION`、`MEDICAL`、`UNEMPLOYMENT` 三个实际金额，金额以十进制字符串表示。可选 `contribution_base`。更正时传当前版本 ID `predecessor` 和非空 `reason`。GET 的 `can_create` 及每行 `can_replace` 决定该月可用的登记或更正入口。 `effective` 标识该月当前已确认版本，在更新的草稿确认前仍指向前版。

## 员工工资标准

`GET /api/hr/wage-settings/` 接受 `employee_name`、`department_id`、`position_name`、`grade_min`、`grade_max` 及标准分页参数。姓名和岗位为子串匹配，岗级区间含两端。响应含北京时间业务日 `as_of`、当前账号可用的 `filters` 及当日在职任用。行内 `standard` 含有效版本、起始日和两位小数的标准合计；没有可见有效版本时返回 null。详情及写操作沿用下列接口。

每行 `can_view_social_bill` 表示在当前任职上有社保账单明文读权，仅用于展示入口。选月后读取 `GET /api/hr/employees/{任职ID}/social-bills/?month=YYYY-MM`，服务端按该员工当月全部有效任职核验。列表只返回这个布尔值，账单依据、金额和办理能力随具体月份读取。

`GET /api/hr/wage-settings/position-names/` 分页返回当前在职、花名册可读且所在部门可查薪标的岗位名称字符串，按名去重，可传 `department_id`。要求 `hr.employee.position_name` 可明文查询，指定部门时沿用部门筛选授权。薪资设置的 `position_name` 接受 1 至 128 个字符，默认按子串查。点选岗位时同时传 `position_match=exact` 按全名查，`contains` 也可显式指定。传匹配方式时必须提供岗位，非法方式返回 400。花名册沿用所选全名匹配。

`GET /api/hr/employees/{任职ID}/wage-standards/` 分页返回可见版本、指定任用当前（离职时为离职日）的有效标准及各版可办理动作。`POST` 同一路径用 `Idempotency-Key` 登记完整草稿。必填 `start`、`amounts`，可选 `end`（不含）、`predecessor` 和 `reason`。`amounts` 按项目代码传金额，折算规则由服务端确定。`POST .../{版本ID}/confirm/` 提交空对象进行确认。两项写入成功均返回 204。[九项口径](system-planning/05-薪资核算规则.md)

更正草稿和已确认标准均提交 `predecessor` 与 `reason`。工作台同时提交 `predecessor_status` 核对选中时的状态。分页记录的 `draft_replaced` 表示旧草稿已有后继，`corrected_from_version` 按可见范围提供原草稿版本号。旧草稿不能再确认或产生第二份直接更正版。

本文记录 2026-11-09 的 `/api/` 规范，统一 HTTP 表达及已实现的管理入口。权限行为遵守[统一权限契约 v1](authorization-contract.md)。最小前端的隔离浏览器联验见[前端实施记录](plans/frontend-foundation-implementation.md)。

## 项目月度目标与每日分解

`/api/pm/monthly-targets/` 在当前账号的项目部门范围内分页。GET 可按 `period_month`、`project_id` 查询，各条件检查对应字段在查询范围内的明文权。`filter_fields` 指示月份控件是否可用。POST 接受项目、目标月、`target_gsv`、`target_settlement`、`target_roi`，使用请求头 `Idempotency-Key`。重复提交相同内容沿用同一草稿。

- `GET /api/pm/monthly-targets/{id}/` 查询指定版本。每日结果取该版本保存的分解行，ROI 取整月目标。
- `POST /api/pm/monthly-targets/{id}/confirm/` 使用空对象确认当前草稿，确认前复查项目期间与分解明细。`POST /api/pm/monthly-targets/{id}/revise/` 基于最新登记版本提交三项目标及 `change_reason`，携带新的幂等键。成功的写入返回 204。
- 列表 `is_effective` 表示该项目该月当前采用的确认版本。新草稿可与原有效版本同时出现。旧授权、重复键异文或项目月份不相交时按现行错误规范返回。

## 花名册联系方式

`POST /api/hr/employees/` 和 `POST /api/hr/employees/{id}/edit/` 的 `mobile`、`emergency_contact_phone` 选填。新增或修改号码使用 11 位中国大陆手机号，与员工手机号登录名采用相同的格式校验。编辑时省略字段保留原值，显式 `null` 清空相应可写字段。Excel 用文本单元格录入；预检和确认按同一规则核对新行，已导入的相同来源和事实仍按原记录重送。填写花名册联系方式与变更登录名分别办理。

## 花名册批量导入

`GET /api/hr/employees/import/upload-template/` 下载空白八列花名册 `mboss-employee-roster.xlsx`。表头为姓名、手机号码、工号、人员类型、部门、职务、直属上级、入职日期，按名称映射列，可另带一列不入库的「序列」。手机号码和直属上级的值选填。每批最多 200 人、512 KiB，自动检查可见工作表前十行。

八列模式使用下述预检、确认接口，提交 `source_record_key=""`。后台用独立来源和表内工号去重，保留工号原值。部门、职务按授权内唯一启用的部门名称和部门内岗位名称解析。直属上级按同表或可见在职人员姓名或工号匹配。预检还回显本次提交的 `input_employee_no`、`department_name`、`position_name` 和 `manager_label`，不返回手机号。预检令牌包含所匹配的部门、岗位、默认岗级和上级工号。提交时复核字段写权，按上级先于下属的顺序创建，按原行序返回结果。手工入职、再入职和原模板维持原有取号规则。

`GET /api/hr/employees/import/template/` 下载空白 XLSX。向同目录 `preflight/` POST JSON，提交 `source_record_key` 及 base64 的 `workbook_data`。返回 `ok`、`file_error`、按 Excel 行号的 `rows`，预检成功时返回 `preview_token`。向 `commit/` POST 原输入并附上该令牌，重新核对权限、目录、证件和来源记录，整批成功才返回 `committed=true`。业务预检错误在 200 报告内，权限不足按平台规范返回 403。行状态为 READY、REUSE、ERROR，确认成功时 READY 表示该次建档。预检仅回显工作簿任用字段。整批确认成功时，按本次任用的可见任职返回 `assignment_id`，`employee_no` 按花名册查看权显示明文、脱敏或省略。任职详情使用 `GET /api/hr/employees/{assignment_id}/` 重新鉴权。受限联系方式从授权详情查阅，证件原号只写入。

正式模板文件名为 `mboss-roster-v4.xlsx`，使用中文表头。旧版 6、12、13 列英文模板继续按原顺序解析。中文用工类型和英文编码归一后再核对来源行。预检和确认的 `rows` 在成功解析任职资料时还回显本次上传的 `department_code`、`position_code`、`employment_type_code` 和 `hired_on`，类型为稳定编码，日期为 `YYYY-MM-DD`。

## 岗位默认和任职岗级

- 岗位 `POST /api/hr/positions/` 可填 `default_grade_level`，明细行操作 `POST /api/hr/positions/{id}/edit/` 可单独修改名称或默认岗级。默认岗级为可空整数，传 null 清空，省略保留。
- 首次入职、再入职和调岗可传 `position_grade_level`，显式整数覆盖默认，0 有效，null 表示本次任职岗级为空。首次或再入职省略时取岗位默认。调岗省略时优先取新岗位默认，同一岗位或目标岗位无默认则保留生效日个人岗级。更改岗位默认仅影响后续办理。
- 首次入职工作簿 v3 在 v2 后增加一列个人岗级，六列 v1、十二列 v2 继续受理。空单元格按默认规则办理，填写个人值须有导入动作对应字段写权。重放相同来源及事实沿用原已保存任职。

`GET /api/hr/employees/{任职编号}/grade-history/` 从所选在职或离职任用分页读取该次任用截至所选任职的各段生效日期、授权岗位名称及个人岗级，最近生效的在前。计数和排序均限授权范围，员工标识、生效日及岗级需要明文读取权。工作台依据详情的 `grade_history_for_assignment` 展示入口。

## 花名册入职与补录

`POST /api/hr/employees/` 必填姓名、入职日、部门、岗位、用工类型。职务、职级、岗级、直属上级、试用计划、联系方式和证件可选。直属上级使用可见在职人员的员工编号。选定岗位后由系统取号。登记失败回滚员工、任用、任职、受限档案及工号序号。

`GET /api/hr/employees/{任职编号}/` 按目标任职和字段权限返回详情。联系方式只在读取单份最新任用详情时按授权解密，证件号码仅写入。`POST /api/hr/employees/{任职编号}/edit/` 只更新提交字段，清空已知可选值用 null。登记或更换证件须成对提交类型和号码。转正、调岗和离职日期仍经各自的行操作确认。

### 撤销误建入职

`POST /api/hr/employees/{任职编号}/withdraw_hire/` 提交 `change_reason` 和管理员本人当前 `password`。接口重新检查当前管理员身份、会话版本、行范围、动作和原因写权。验密失败计入认证限流。成功返回 204，凭证或原因有误返回 400，身份或范围不足返回 403，已有后续业务返回 409，限流返回 429。成功审计关联原任职编号，密码不进入审计。

`employment_state=pending` 查询尚未到入职日的任用，要求入职日明文查询权。部门与岗位按入职任职段匹配，项目按入职日匹配。撤销不释放工号，同一原台账人员行导入返回行级错误。

## 花名册查询与项目经历

- `GET /api/hr/employees/` 及任职详情 `GET /api/hr/employees/{id}/` 返回可见的 `department_id`。任职部门编号与该部门目录名称均可明读时，另返回 `department_name`（目录现名）及有留存值的 `department_name_snapshot`（本段任职登记名）。旧记录缺少登记名时省略后者。
- `GET /api/hr/employees/filter-options/position-names/` 分页返回可见任职记录中去重的岗位名称字符串，可传 `employment_state`、`department_id`。在职取当天、待入职取首日、离职取最后在职日。候选与列表查询均要求 `hr.employee.position_name` 明文查询权，部门和任职状态沿用花名册权限。
- 列表可传 `position_name` 匹配任职名称，和 `position_id` 互斥。名称须为非空文本，最长 64 个字符。可与搜索、部门等条件取交集。

- `GET /api/hr/employees/` 支持姓名或工号模糊查询 `search`、部门／岗位／项目编号 `department_id`、`position_id`、`project_id`，以及含两端的岗级 `grade_min/max` 和入职日期 `hired_from/to`。参数取交集后分页。默认在职，`employment_state=left` 查各次已离职任用，项目按离职最后一天匹配。
- `GET /api/hr/employees/filter-options/` 返回当前账号可用条件。`GET /api/hr/employees/filter-options/{department_id、position_id 或 project_id}/` 分页读取授权目录。隐藏字段不可用来匹配或推断记录数。
- 员工详情返回 `projects_for_assignment` 时，可用该任职编号请求 `GET /api/hr/employees/{任职编号}/projects/`。在职、已离职和待入职任用均按同一规则分页，结果包括项目编号和名称、授权可见的直播间名、角色、本次任用内的实际适用起止日。待入职详情可含入职日之后才生效的已确认安排。项目结束和离职当天计入，成员关系的失效日不计入。
- 在职员工详情含 `can_link_projects=true` 时，可从 `GET /api/hr/employees/{任职编号}/project-links/` 分页读取当天有效且可新增成员的项目、角色与直播间。`POST` 到同一路径，提交 `links` 数组，每项含 `project_id`、`role_code`，直播间角色另含 `project_room_id`。服务端按目标部门、字段和任用重查并整批提交，成功返回 204，超出同时有效的 10 个品牌上限返回 409。

- 有派生字段查询权时，花名册可按 `age_min`、`age_max`（非负整数周岁，含两端）及 `sex`（`M` 或 `F`）筛选。条件与其他筛选取交集，再计算总数。详情的 `age`、`sex` 优先按可校验居民身份证派生，否则分别采用 HR 核验出生日期和性别。缺少对应依据的字段为 null，隐藏或脱敏字段按既有授权裁剪。
- 建档或编辑档案时提交 `verified_birth_on`、`verified_sex` 中本次已核验的字段，同时填写 `demographic_source_ref`（1–128 字材料索引）。显式 null 表示清除该字段。填入有效居民身份证时曾有的补录值留存为历史。当前任用且三项核验字段获准明文读取时，可从 `GET /api/hr/employees/{任职编号}/verification-history/` 分页回查本版改动、材料索引、经办账号和时间。
- 登记或更换 `CN_ID` 时检查 18 位结构、实际出生日期及末位校验码，错误返回 400 并回滚登记。护照及其他证件沿用各自登记入口。

## 已确认工资查询和详情

`GET /api/hr/payroll/` 先限定可见的有效实发版本，再筛选和分页。响应中的 `filter_fields` 列出当前账号可以使用的条件。

- `filter_fields` 含 `project_id` 时，可从花名册项目目录 `GET /api/hr/employees/filter-options/project_id/` 读取项目，向工资列表传入所选编号。后端按每笔工资所属自然月匹配授权的已确认成员关系、任用及房间有效期间，多条关系只返回一笔原工资。
- 使用项目条件时，`employee_month_net` 给出稳定员工在工资所属月及该币种可读工资单的实发合计。保留原单 `net_amount`、分页与明细操作；个人合计跨分页计算。隐藏或脱敏的金额不能通过合计还原。

- `period_month` 按工资所属月查询。可加 `end_month` 查含首尾月的区间。仅填结束月份或月份倒序返回 400。
- `employee_name`、`employee_no`、`department_name` 分别模糊匹配工资单上留存的姓名、工号、计薪部门。每项需对应工资字段在查询范围内可明文读取。
- `position_name` 按采用的任职岗位匹配，`grade_min/max` 按确认应发时的岗级快照匹配，`hired_from/to` 按该次任用匹配。`sex` 沿用花名册双重范围校验及查询审计。这些条件均需工资工号、HR 员工标识及相应人事字段的明文权，越权条件返回 403。
- `GET /api/hr/payroll/{id}/` 按字段权限返回 `gross_amount`、`personal_social_amount`、`tax_amount`、`net_amount`。各值取自该笔工资确认版本。应发、实扣社保、采用个税三个字段在详情请求中提供。

## 场次经营区间累计录入

`POST /api/pm/live-intervals/cumulative/` 采用原区间的创建权限和幂等键。提交已确认的 `session_id`、区间开始和结束，以及 `source_reference` 对象中的 `series`（平台累计序列）、`since`（带时区的累计起点）、`reference`（原始依据）。`gmv`、`ad_spend` 分别接收 `opening` 和 `closing` 十进制值。至少一项完整。成功为 204，沿用原区间确认入口。

累计原单的 `revise/` 以相同结构提交依据、需更正的金额及原因。省略的指标继续采用两张原凭据的对应读数。详情中的 `cumulative` 仅返回该账号可查看的依据和金额；直接区间仍采用原有标量格式。

实播场次、参与段、经营区间和个人归因列表支持可选 `recent=1`，按新登记的主键倒序分页。工作台采用这个顺序，保存后在第一页继续确认。原有调用省略参数时沿用原顺序。

## 项目班次经营日报

`GET /api/pm/shifts/{id}/operating-day/` 返回该班所在项目直播间及业务日、按实际班次可见范围过滤的 `results`，以及可查看全天时的 `day_total`。GMV、投放和小时均以十进制字符串输出，`roi` 保留两位小数。字段被裁剪时省略，来源待核或分母为零时为 `null`。只读查询沿用排班、实播和区间的查看权限。响应使用 `private, no-store`。

## 项目排班发布

改班签审前，从 `GET /api/pm/shifts/{id}/approve/` 或 `reject/` 传入列表上的 `pending_change_id`。响应包含获准的申请字段和 `before`、`after` 两份冻结计划，逐字段显示时段、状态和可见人员。读取时校验相应签审动作、必填字段写权及申请编号读权。单号已变化返回 409。向同一路径 POST 原申请编号和 `review_note` 办理签审，服务在事务内再次核对。

发布候选和冻结班次行可含 `release_crew`。每人按计划岗位返回获准的 `host_id`、`second_host_id` 或 `control_id`，姓名 `full_name` 和计划百分数另按字段授权。只有可见人员才返回该列表。候选采用当前班次与有效任职，快照使用该次发布保存的人员和姓名。

`GET /api/pm/schedule-releases/` 分页查发布历史。`POST` 提交 `project_id`、`date_from`、`date_to`、`shift_revisions` 和可选的 `publish_note`。每个班次含 `id` 和 `revision_no`，首发使用 `Idempotency-Key`。`/{id}/republish/` 通过原批次确定基线，同一基线和内容可安全重试。首次和重新发布的候选分别从 `/options/` 和 `/{id}/options/` 读取，传入项目和起止日。`/{id}/` 按原版返回当前账号可读的冻结时段。

## 项目排班人员候选

`GET /api/pm/shifts/project-options/` 返回本账号可读且可填写排班必填项的项目，含项目 ID，以及获准的名称和编号。`GET /api/pm/shifts/projects/{项目ID}/room-options/` 按该项目返回已确认的直播间关联，可见字段包括关联 ID、房间 ID、生效日和截止日（不含当日）。房间名称还须有字典名称读取权。

两者接受标准分页参数，先限定授权范围再计算总数。不存在和无权办理的项目均拒绝查询其直播间。创建班次继续向 `POST /api/pm/shifts/` 提交所选关联的 `project_room_id`，服务端按关联所属项目、完整时段和成员角色验证。

`GET /api/pm/shifts/host-options/` 接收 `project_room_id`、`business_date`、带时区的 `planned_start_at` 和 `planned_end_at`，支持 `page`、`page_size`。校验目标直播间建班权限、班次边界和筛选字段读取权。分页返回员工编号及可读的姓名、工号；同一员工最多一项。`POST /api/pm/shifts/` 沿用 `host_id`，提交时按同一班次时段复核人员来源，并执行现有冲突检查。

候选接口可选 `field`，取 `host_id`（默认）、`second_host_id` 或 `control_id`，按对应字段的写权限和角色返回。排班新增允许提交第二名主播和场控；双主播须同时提交十进制百分数 `host_share_percent`、`second_host_share_percent`。保存使用同一幂等键复核人员、份额和时间。班次详情的「计划参与人员」受排班字段、成员及 HR 历史任职权限共同约束。

## 响应与兼容性

项目建档 `POST /api/pm/projects/` 使用同一次提交保存主档、名单、条款和本月目标。新请求必填 `leader_id` 和 1–5 个 `host_ids`，已有项目可继续读取。允许填写 `ends_on`、`opening_status`（ONGOING / ENDED）、`assessment_note`。佣金在 `commission_rate`、`commission_amount`、`commission_note` 中选择一项。成功返回 204，有读取权时返回 Location，重复提交沿用同一 Idempotency-Key。

`GET /api/pm/projects/{id}/` 按字段授权返回建档目标、条款、房间、人员、ROI 方案和计薪方案。成员新增 `POST /api/pm/members/` 须选 `project_id` 或 `project_room_id` 之一。前三种管理角色用项目，实际执行角色用项目直播间。详情的 `paid_fields`、`member_fields`、`plan_fields` 仅表示当前目标上的可写字段。

HR 独立建方案使用 `POST /api/hr/performance-schemes/`，项目选用方案使用 `POST /api/hr/scheme-bindings/<项目主键>/`。方案创建支持 Idempotency-Key，同一次创建重试应沿用原键和原内容。

Web 端维护已保存的方案时使用下表。各入口均为同源 POST，须通过 CSRF、现有方案保存权限和读取范围检查。成功返回 204，客户端重新读取。移除仅在工作列表和可选范围中生效，保留底层数据及审计。

| 路径（相对 `/api/hr/`） | 请求及约束 |
|---|---|
| `performance-schemes/<id>/update/` | 完整建档字段与当前 `revision`。仅原作者且未关联项目、人员方案或正式版本时可原地更新。版本冲突或已引用返回 409。 |
| `performance-schemes/<id>/archive/` | 只传 `revision`，使用与修改相同的作者、字段、修订和未引用检查。 |
| `custom-commission-rules/<id>/archive/` | 传 `project_id`、`revision`。校验项目及关联范围，只允许创建人移除未发布草稿。编辑继续向原草稿保存接口传 `id` 和 `revision`。 |
| `special-reward-templates/<id>/archive/` | 传最新版本的 `revision`。只允许系列创建人以最新一版的编号发起，整组从列表移除。编辑沿用 `previous_id` 新建版本。 |

通用方案对可明读配置的作者返回 `revision`、`can_modify`，草稿和专项列表使用 `can_archive`。客户端同时检查已有的写能力。服务端在事务内校验，禁止通过过期编号重新发布或关联已移除的记录。

历史角色方案试算接口 `POST /api/hr/project-plans/trial/` 接收 member_id、scheme，列出所需输入，另传 sample 返回金额。旧版发布接口 `POST /api/hr/project-plans/` 接收名称、有效期、样例及预期金额，复算相符后返回 204。已有同角色方案通过 `/{绑定编号}/bind/` 复用同一版本。

`POST /api/hr/project-plans/{绑定编号}/month-review/` 接收 member_id、period_month（YYYY-MM）。方案使用结款时同时提供 settlement_feedback_id 和 coverage_note。预览返回金额、来源版本、是否需要更正原因及已确认的绩效结果编号。确认时附预览 version，更正时另附 reason。服务端在项目锁内重新计算，成功返回 204。

在项目详情关联人员使用 `POST /api/pm/members/`。历史直播间 ROI 接口 `POST /api/hr/roi-plans/` 和 `POST /api/hr/roi-plans/{来源绑定编号}/bind/` 保留兼容。后者接收 `project_room_id`、`role_code`、`valid_from` 和可选的 `valid_to`。服务端复核来源明文字段、目标发布权限和版本有效期，复算留存样例。相同目标、角色、期间和版本重复提交返回 204。

除私有文件附件下载外，成功使用 JSON 对象，保持已有登录、本人身份、菜单和健康响应，不追加包裹层。详情返回白名单字段；列表固定为 count、next、previous、results，分页链接在无对应页时为 null。金额继续输出 Decimal 字符串。

- GET 返回 200；创建返回 201 及新对象的允许字段。
- 管理修改、授权替换、成员增删、退出等无返回内容的操作返回 204，正文为空。
- 写入权不附带读取权。普通委派写入成功不回显角色、成员或其他未经读取授权的数据。
- `/api/` 响应统一 `Cache-Control: no-store`；健康检查仍只返回 `{"status":"ok"}`，不访问数据库，不表示业务就绪。

失败示例为 `{"code":"access_denied","detail":"资源不可用或无访问权限。"}`。code 供程序判断，detail 为固定安全说明。保留已有 detail，新增稳定 code；不返回堆栈、SQL、异常原文、输入值或敏感字段。不要解析中文提示控制前端行为。

| HTTP | code | 用途 |
|---|---|---|
| 400 | invalid_request | 输入、JSON、查询或资源规则不合法 |
| 401 | authentication_required | 未认证或凭证无效；保留 WWW-Authenticate: Session |
| 403 | access_denied | 无权限、强制改密、CSRF 拒绝或受控目标不可用 |
| 404 | not_found | 路由不存在或页码超出范围 |
| 405 | method_not_allowed | 方法不支持；保留 Allow |
| 406 | not_acceptable | 请求不接受 JSON |
| 413 | request_too_large | 请求超过框架允许大小 |
| 415 | unsupported_media_type | 无法解析的媒体类型 |
| 429 | rate_limited | 凭证限流；保留 Retry-After |
| 500 | internal_error | DRF 之外的框架执行失败 |
| 503 | service_unavailable | 服务、数据库或未知资源执行错误 |

受控对象不存在和越权统一为 403，不先返回 404 暴露存在性；路由和分页的 404 不用于证明业务对象存在。错误中间件覆盖非 DRF 的 CSRF、路由和调试页，开发模式同样返回安全 JSON；应用外的代理错误需在部署阶段配置。

## 输入、查询与分页

客户端管理请求使用 application/json，对象字段和嵌套授权项均为白名单，未知字段整体拒绝。不得提交 actor、认证版本、服务端声明路径或自称已授权的标记。PATCH 元信息不能修改保护标记、内置标记或授权内容。

控制面列表默认每页 50 条，page 从 1 开始，page_size 为 1～100。负数、零、非数字、超过上限或重复参数返回 400，超出实际页数返回 404。按主键或固定编码稳定排序，不接受客户端任意过滤、搜索、排序或聚合参数。新管理详情和写入入口拒绝查询参数。

业务资源须先 scope.filter，再进行受控查询和分页，输出逐对象调用 project；新增查询参数须先验证该字段在整个授权范围内为明文。不能把超级控制面查询用作业务资源的授权方式。

## 认证与初始化

沿用同源数据库 Session 与 CSRF：GET `/api/core/auth/csrf/`，POST `/api/core/auth/login/`，登录后重新获取 CSRF token；写入携带 X-CSRFToken 和当前 Cookie。认证自助和账号控制面见[认证实施记录](plans/authentication-implementation.md)。没有公开注册、默认密码或自动创建管理员。

HTTP 不开放目录同步。维护人员核对目标库后按开发文档迁移、显式同步目录并初始化账号；本轮只在隔离随机测试库执行这些步骤。目录存在不等于启用，也不产生角色或授权。

## 已实现管理入口

下表路径均以 `/api/` 开头；目标 id 不是调用者身份。

| 路径 | 方法 | 授权与行为 |
|---|---|---|
| core/accounts/ | GET / POST | 既有超级账号控制面，列表改用公共分页 |
| core/auth/password/ | POST | 本人提交 `old_password`、`password`。新密码为 8 至 256 个字符，保留空白，须与当前密码不同。首次登录、重置后和主动修改均适用。成功后轮换当前会话，撤销其余会话 |
| core/accounts/{id}/password/ | POST | 超级管理员重置临时密码，仍使用开户时的强度规则。重置后撤销原会话，账号下次登录须自行改密 |
| core/auth/capabilities/ | GET | 本人当前 platform_control 布尔值，未改密返回 false；只控制导航，不授予业务或后续写权 |
| rbac/menus/ | GET | 本人当前有效菜单；不从菜单推导动作权限 |
| rbac/roles/ | GET / POST | 超级分页读取、创建空角色；默认受保护 |
| rbac/accounts/{user_id}/roles/ | GET / PUT | 超级管理员核对账号所属部门和可分配角色。内置岗位返回 preset、description。电脑端提交 role_ids、expected_role_ids 和读取时的 expected_department_id，部门或角色已变化时整批拒绝。兼容旧调用省略部门基线 |
| rbac/roles/{role_id}/ | GET / PATCH | GET 仅超级可读；PATCH 由超级或具备 edit 动作、对应写字段及 can_edit 委派者调用 |
| rbac/roles/{role_id}/protection/ | PUT | 超级提交 protected；仍检查敏感能力及委派约束 |
| rbac/roles/{role_id}/authorizations/ | GET / PUT | 超级读取或完整替换 menus、grants，非法项整体回滚 |
| rbac/roles/{role_id}/delegations/ | GET | 超级分页读取该管理角色的委派 |
| rbac/roles/{role_id}/delegations/{target_role_id}/ | PUT | 超级提交 can_assign、can_edit；两项 false 明确回收 |
| rbac/roles/{role_id}/members/ | GET | 超级分页读取成员最小身份，不返回凭证或内部版本 |
| rbac/roles/{role_id}/members/{user_id}/ | PUT / DELETE | 超级或具备 assign、members 写权及 can_assign 委派者增删关联；正文为空对象，无成员资料回显 |
| rbac/modules/ | GET | 超级分页查看已发布模块，不返回内部控制锁载体 |
| rbac/modules/{module_code}/ | PATCH | 超级提交 enabled；只修改开关，不赋权 |
| rbac/permissions/ | GET | 超级分页读取已发布权限目录，不暴露适配器及内部摘要 |
| org/departments/ | GET / POST | 超级分页读取或创建最小部门 |
| org/departments/{department_id}/ | GET / PATCH | 超级读取或修改，父链和成功审计在统一锁事务内核对 |

普通管理员不能读取上述超级清单或详情，edit/assign 不自动扩展为 view。普通委派页面使用以下独立只读端点；权限以契约的 BASE-08 增补为准。

| 相对路径（前缀 /api/） | 方法 | 读取边界 |
|---|---|---|
| rbac/delegated-roles/ | GET | role view 与当前有效显式委派取交集后分页，仅普通目标角色 |
| rbac/delegated-roles/{role_id}/ | GET | 同上，字段逐项投影；无权与未知目标同为 403 |
| rbac/delegated-roles/{role_id}/members/ | GET | 另需 can_assign 委派和 member view，按成员范围与保护条件过滤后分页 |
| rbac/delegated-roles/{role_id}/candidates/ | GET | 同上，仅有效且未加入的普通账号；目标停用时无候选 |

列表遵守统一分页参数，不接受自由搜索或排序；详情不接受查询参数。角色公开 id，name/description/is_active 依据 view 字段策略省略；editable_fields、can_assign、can_view_members 是实时交互提示，不是授权凭证。成员公开 id，username/display_name/is_active 依据 member view 逐对象投影；无脱敏器的 MASKED 字段省略，不输出保护身份、部门、完整角色或认证资料。空 CUSTOM 或全部失效的部门范围按统一策略拒绝。

成员读取范围不改变既有 assign 写入范围。页面仅从获准读取的候选中选择；写入继续使用原角色 PATCH 和成员 PUT/DELETE，事务服务重新检查动作、字段、委派和防自授条件，返回空 204。

超级控制面允许配置关闭模块的授权和恢复开关，这是契约已有的初始化、恢复边界；业务接口及普通委派仍受模块开关限制。普通管理员不能分配给自身、超级账号或受保护角色成员，不能编辑含这些成员的普通角色。所有写入调用既有服务，不直接修改权限表。

授权替换示例（只表示 rbac 管理能力）：

```json
{
  "menus": [],
  "grants": [{
    "action": "rbac.role.action.edit",
    "scope": "ALL",
    "departments": [],
    "fields": [{
      "code": "rbac.role.field.name",
      "read_state": "HIDDEN",
      "can_write": true
    }]
  }]
}
```

该敏感动作只能交给受保护管理角色，普通目标角色不能持有。PUT 必须同时提交 menus 和 grants，两个空数组表示全部回收。每份 Grant 独立绑定范围和字段；CUSTOM 部门集合不含下级，rbac.role 只支持 ALL。每个集合输入上限为 1000 项；重复授权、错误种类、跨资源字段或不支持范围由统一服务拒绝。

没有角色/部门物理删除、HTTP 批量授权写入、业务文件导出或任务入口。独立私有文件的上传下载见下节，不能代替业务内容授权。

## 私有文件

`infra.file` 独立受控，所有动作敏感，模块启用后仍须保护角色显式授权。归属由服务取当前账号及部门快照，接口不接收 owner、department、存储路径或有效期。

| 相对路径（前缀 /api/） | 方法 | 语义 |
|---|---|---|
| infra/files/ | GET | view 范围内未撤销、未到期元信息分页；附 can_upload 提示 |
| infra/files/ | POST | create 及 filename/content 写权；原始二进制，成功空 204 |
| infra/files/{id}/ | GET / DELETE | view 元信息 / delete 逻辑撤销（空 204） |
| infra/files/{id}/download/ | GET | 独立 download 范围及 content=PLAIN；不借用 view 字段 |

上传 Content-Type 必须为 application/octet-stream，X-File-Name 为 UTF-8 百分号编码文件名，Content-Length 为正整数，带同源 Session/CSRF；不支持 multipart、分块传输或附加查询参数。最大 10 MiB，格式限 txt/csv/pdf/png/jpg/jpeg/xlsx/docx，按签名或结构校验；空文件、非法名称/格式/长度为 400，超限为 413，不支持媒体类型为 415。固定 7 天访问有效期，不代表到期自动物理清理。框架或代理在服务之前的缓冲和请求限额需部署时另行配置。

元信息公开 id/created_at，filename/size_bytes/media_type/expires_at 受 view 字段策略控制；不返回 content、归属、摘要或存储键。逐行 can_download/can_revoke 为交互提示，每次调用服务重新鉴权。列表遵守统一分页参数，无任意筛选/排序；过期、撤销及范围过滤先于计数。

下载请求 Accept 使用 */*（失败仍为统一 JSON）。成功固定 application/octet-stream、Content-Disposition: attachment、nosniff、no-store；文件名只在 download 自身 filename=PLAIN 时输出，否则为 file-{id}.bin。摘要或长度不符拒绝输出；审计失败返回 503。无 Range、在线预览、公开静态链接或临时签名链接；已开始传输的响应不能追撤，后续每个请求重查。

## 字典与安全审计

以下入口均需 infra 模块已启用及资源显式 Grant；超级身份不绕过。菜单只决定页面入口，权限规则见契约 BASE-09 增补。

| 相对路径（前缀 /api/） | 方法 | 语义 |
|---|---|---|
| infra/dictionaries/ | GET / POST | 类型分页 / 创建，分别使用 dictionary view/create |
| infra/dictionaries/{id}/ | GET / PATCH | 类型详情 / 元信息修改，分别使用 view/update |
| infra/dictionaries/{dictionary_id}/items/ | GET / POST | 另需父类型 view，子资源独立 view/create；父类型停用禁止创建 |
| infra/dictionaries/{dictionary_id}/items/{id}/ | GET / PATCH | 子项必须属于路径类型；父类型停用禁止修改 |
| infra/audit/ | GET | 受限分页、动作/资源精确筛选及起止时间 |
| infra/audit/{id}/ | GET | 同一字段投影的只读详情，未知与无权同为 403 |

字典创建需 code、name，可选 description、sort_order（0～2147483647）、is_active；缺省为空说明、排序 0、启用。修改禁止 code/dictionary_id，仅接受其余元信息。全部提交字段检查写权，成功均为空 204，客户端另凭 view 重读。id、dictionary_id 为公开字段；其余字段按 view 省略。列表附 create_fields，逐行附 editable_fields，均为实时提示；没有子资源授权时父类型链接不意味着子项可读。

审计列表除 page/page_size 外接受 action、resource_code、start、end 单值参数，时间为 ISO 8601，start ≤ end；详情不接受查询参数。筛选字段必须在授权范围内明文，query_fields 返回允许筛选的字段名；id/created_at 公开，其余外部字段受控。原始 detail、actor_id、request_id 永不返回，actor_label 的 MASKED 由服务端输出固定遮蔽值。默认按 id 倒序；列表计数是本次查询时的快照，不包含随后写入的本次读取事件。

审计每次成功读取在输出前追加一条安全事件，记录失败则返回 503；不递归查询新事件内容。没有修改、删除、导出下载接口，保留策略为持续保留、不自动清理。所有列表仍采用统一有界分页，未知、重复或任意排序参数拒绝。

### HR 绩效方案及项目关联

创建成功返回 204。有方案读取权时，`Location` 指向 `GET /api/hr/performance-schemes/{id}/`，按现有字段权限回读。同一创建请求重送返回原位置，同名独立创建使用不同编号。只有创建权时响应保持空体且省略位置。

列表的 `capabilities.can_choose_project` 用于显示继续办理的入口。`GET /api/hr/performance-schemes/project-options/` 提供可读项目名称且可完整写入软关联的项目，先按部门裁剪再分页。项目编码按读取权返回。打开选择器只读取候选，绑定仍通过原接口另行提交。

`capabilities.can_view_linked_projects` 表示可从方案库回查项目。`GET /api/hr/performance-schemes/{id}/linked-projects/` 接受 `page` 和 `page_size`。按保存的方案编号、可读关联及项目部门交集筛选后，按项目名称和编号稳定排序。行含 `id`、`name` 及获准的 `project_code`。范围内没有关联时返回空页，查看无需绑定写权。

`GET /api/hr/performance-schemes/position-options/` 要求可完整创建方案，按页返回可读取名称和启用状态的在用岗位。每项含 id、name，code、department_name 按字段及部门范围提供。创建 POSITION 规则时重新核对岗位。方案列表和详情沿用原 rule 结构，岗位可辨认时另给 position，包括当前可读的名称、编码、部门名称及 is_active。停用岗位可在原方案回读。

`GET/POST /api/hr/performance-schemes/` 使用 hr.commission_scheme。创建需 plan_name、basis、rule、manual_adjustment。basis 为 GSV、NET_SETTLEMENT 或 NET_PROFIT。RANK 使用 rates 百分数文本数组，按同项目主播 GSV 名次从第一名依次录入。EQUAL 使用 rate，POSITION 使用可读有效岗位的 position_id 及 rate。

`GET/POST /api/hr/scheme-bindings/<项目主键>/` 使用 hr.scheme_choice 的项目部门范围。POST 提交 scheme_id、audience。PROJECT 只登记备选，PERSON 另传 employee_id，ALL 为当前成员逐人设置。个人在同项目的选择唯一。GET 返回授权的 options、choices 和 write_fields。写入在事务内核验来源方案和目标范围。新方案当前不产生工资金额。

GET 还返回 `members`（去重的可办理人员或已获准读取的绑定人员）与 `all_members_snapshot`。姓名和当前任用工号按花名册授权提供。完整名单可办理时，工作台把快照作为 `member_snapshot` 随 ALL 提交。服务端在项目锁内复核，人员集合变化返回 409；既有 API 调用可继续不传。项目列表与详情根据 `scheme_binding_link` 提示可查看关联方案。


## 使用助手

/api/assistant/ 复用同源会话及 CSRF。POST ask/、feedback/ 需 Idempotency-Key；问答、手册、反馈队列分权。


使用助手的 ask/ 可显式传入 channel=general，省略时按本地手册处理。通用模式只传本轮问题，不携带历史。供应商无有效结果时返回 503，不保存答复。

使用助手的 ask/ 手册模式支持布尔选项 manual_ai（省略为关闭），且必须服务端启用才允许发送经权限校验的本轮问题与摘录；结果 mode=rag 表示通过证据校验的模型答复，不代表模型有业务操作权限。
