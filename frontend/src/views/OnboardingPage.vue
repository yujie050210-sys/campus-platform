<script setup lang="ts">
import OnboardingWizard from "../components/OnboardingWizard.vue";
import PageHeader from "../components/PageHeader.vue";
</script>

<template>
  <div class="page">
    <div class="container container-narrow">
      <PageHeader
        eyebrow="首次使用"
        title="开始配置工作区"
        subtitle="设置本地画像并上传首份资料，即可体验带原文引用的校园问答。"
      />
      <OnboardingWizard />
    </div>
  </div>
</template>
