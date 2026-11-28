import type { ActionCatalog } from './rowActions'

const labels = {
  expected_revision_no: '项目版本', base_revision_no: '排班版本', pending_change_id: '待审申请编号',
  change_reason: '变更依据', correction_reason: '更正原因', effective_at: '生效时间（北京时间）',
  effective_on: '生效日期', ends_on: '项目最后一天', review_note: '审核说明',
  source_summary: '采用来源', source_version: '依据版本', review_summary: '来源复核结果',
  gsv_source_id: '确认 GSV 版本编号', replacement_room_id: '新直播间',
}
const stopBinding = {
  label: '结束绑定', fields: ['effective_on', 'change_reason'], labels, danger: true,
  confirm: '从所选日期起结束这条绑定，历史记录保留。',
}
const recalculate = { label: '复核并确认新版本', fields: ['change_reason'], labels,
  confirm: '根据当前有效来源重新计算并确认，原版保留。' }
const sources = { label: '查看来源和版本', detail: true, labels }

const actions: ActionCatalog = {
  'pm.schedule_release.menu.manage': {
    detail:{label:'查看发布快照',detail:true,labels:{release_crew:'计划人员'}},
    republish:{label:'重新发布',fields:['date_from','date_to','shift_revisions','publish_note'],optional:['publish_note'],prefill:true},
  },
  'pm.live_session.menu.manage': {
    revise:{label:'更正实播时段',fields:['business_date','actual_start_at','actual_end_at','correction_reason'],prefill:true},
  },
  'pm.participant.menu.manage': {
    revise:{label:'更正参与段',fields:['member_id','joined_at','left_at','performance_share','correction_reason'],optional:['performance_share'],prefill:true},
  },
  'pm.live_interval.menu.manage': {
    revise:{label:'更正区间读数',fields:['gmv','ad_spend','source_reference','correction_reason'],optional:['gmv','ad_spend'],prefill:true},
  },
  'pm.attribution.menu.manage': {
    revise:{label:'更正个人归因',fields:['session_metric_id','personal_gsv','personal_ad_spend','source_reference','correction_reason'],optional:['personal_gsv','personal_ad_spend'],prefill:true},
  },
  'pm.client.menu.manage': {
    edit: { label: '编辑客户', fields: ['name', 'short_name'], optional: ['short_name'], prefill: true },
    disable: { label: '停用客户', danger: true, confirm: '停用后无法为该客户新建项目。' },
    enable: { label: '启用客户' },
    delete: { label: '删除误建客户', danger: true, confirm: '仅可删除没有任何业务记录引用的客户。删除后无法恢复。' },
  },
  'pm.room.menu.manage': {
    edit: { label: '编辑直播间', fields: ['name'], prefill: true }, enable: { label: '启用直播间' },
    disable: { label: '停用直播间', danger: true, confirm: '停用后无法为项目选择该房间。' },
    delete: { label: '删除误建直播间', danger: true, confirm: '仅可删除未被使用的房间。删除后无法恢复。' },
  },
  'pm.monthly_target.menu.manage': {
    detail:{label:'查看预算分解', detail:true},
    confirm:{label:'确认月预算',confirm:'确认后，本版月目标用于该项目当月的经营和收入查询。'},
    revise:{label:'更正月预算',fields:['target_gsv','target_settlement','target_roi','change_reason'],prefill:true},
  },
  'pm.project.menu.manage': {
    edit: { label: '变更项目名称', fields: ['name', 'expected_revision_no', 'effective_at', 'change_reason'], labels, prefill: true },
    roster: { label: '调整负责人和主播', fields: ['effective_on', 'leader_id', 'host_ids', 'change_reason'], labels },
    terms: { label: '变更基础费和比例佣金', fields: ['effective_on', 'base_service_fee', 'commission_rate', 'change_reason'], labels },
    end: { label: '结束项目', fields: ['expected_revision_no', 'ends_on', 'change_reason'], prefill: true, labels, danger: true,
      confirm: '结束项目并截短相关成员和房间关系。' },
  },
  'pm.project_room.menu.manage': {
    replace: { label: '更换直播间', fields: ['replacement_room_id', 'effective_on', 'change_reason'], labels }, end: stopBinding,
  },
  'pm.member.menu.manage': {
    replace: { label: '调整成员', fields: ['employee_id', 'role_code', 'effective_on', 'change_reason'], labels,
      options: { role_code: { HOST: '主播', CONTROL: '场控', CONTENT: '内容', OPERATOR: '运营' } } },
    end: stopBinding,
  },
  'pm.shift.menu.manage': {
    operating_day: { label: '班次经营日报' },
    detail: { label: '查看班次详情', detail: true, labels },
    edit: { label: '调整时间', fields: ['base_revision_no', 'planned_start_at', 'planned_end_at', 'change_reason'], labels, prefill: true },
    cancel: { label: '取消排班', fields: ['base_revision_no', 'change_reason'], labels, prefill: true, danger: true,
      confirm: '取消申请将按该班次的审核规则处理。' },
    approve: { label: '通过改班申请', fields: ['pending_change_id', 'review_note'], labels, prefill: true },
    reject: { label: '驳回改班申请', fields: ['pending_change_id', 'review_note'], labels, prefill: true, danger: true },
  },
  'pm.reading.menu.manage': {
    confirm: { label: '确认读数' },
    edit: { label: '编辑草稿', fields: ['correction_reason', 'gmv', 'ad_spend', 'gsv'], optional: ['gmv', 'ad_spend', 'gsv'], labels, prefill: true },
    revise: { label: '建立更正草稿', fields: ['correction_reason', 'gmv', 'ad_spend', 'gsv'], optional: ['gmv', 'ad_spend', 'gsv'], labels, prefill: true },
    void: { label: '作废草稿', fields: ['change_reason'], labels, danger: true, confirm: '作废当前草稿，原确认版继续有效。' },
  },
  'pm.month_metric.menu.manage': { detail: sources, recalculate: { ...recalculate,
    fields: ['change_reason', 'gsv_source_id'], optional: ['gsv_source_id'] } },
  'pm.month_result.menu.manage': { detail: sources, recalculate },
}
export default actions
