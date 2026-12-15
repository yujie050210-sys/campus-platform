<script setup lang="ts">
import { ArrowLeft } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import EvalReportPanel from "./EvalReportPanel.vue";
</script>

<template>
  <div class="page" data-testid="eval-report-page">
    <div class="container">
      <PageHeader
        title="评测报告（只读）"
        subtitle="冻结 36 题检索排序（稀疏 / 256 维字符哈希 / RRF）、门控消融与模拟/真实生成分报。"
      >
        <template #actions>
          <RouterLink class="btn btn-quiet btn-sm" to="/library/quality">
            <ArrowLeft :size="13" /> 返回知识库质量
          </RouterLink>
        </template>
      </PageHeader>
      <EvalReportPanel />
    </div>
  </div>
</template>
