<script setup lang="ts">
/** 逐类对照本笔已确认的工资加减项，展示接口核对后的金额，不在浏览器另行计算。 */
type Item = {category_code:string; additions:string; deductions:string}
type Composition = {items:Item[]; additions:string; deductions:string}
defineProps<{composition:Composition; gross:string}>()
const names:Record<string,string> = {
  ATTENDANCE:'出勤工资', PERFORMANCE:'绩效', REWARD:'奖励', PENALTY:'扣罚', OTHER_PENALTY: '其他扣罚',
  BUSINESS:'经营调整', CORRECTION:'历史补差',
}
</script>

<template>
  <section class="gross-composition" aria-label="应发加减项">
    <h3>应发加减项</h3>
    <table aria-label="本笔工资加项与减项">
      <thead><tr><th scope="col">工资项目</th><th scope="col">加项（元）</th><th scope="col">减项（元）</th></tr></thead>
      <tbody>
        <tr v-for="item in composition.items" :key="item.category_code">
          <th scope="row">{{names[item.category_code] ?? item.category_code}}</th>
          <td>{{item.additions}}</td><td>{{item.deductions}}</td>
        </tr>
      </tbody>
      <tfoot><tr><th scope="row">合计</th><td>{{composition.additions}}</td><td>{{composition.deductions}}</td></tr></tfoot>
    </table>
    <p>综合收入（应发）＝ {{composition.additions}} − {{composition.deductions}} ＝ <strong>{{gross}} 元</strong></p>
  </section>
</template>

<style scoped>
.gross-composition{margin:20px 0;overflow-wrap:anywhere}
h3{margin:0 0 8px}table{width:100%;border-collapse:collapse;table-layout:fixed}
th,td{padding:8px 4px;border-bottom:1px solid var(--line);text-align:right;font-variant-numeric:tabular-nums}
th:first-child{text-align:left}tbody th{font-weight:400}tfoot td{font-weight:600}
p{margin:8px 0;font-variant-numeric:tabular-nums}
</style>
