<script setup lang="ts">
import { FilePlus2, BookOpen, NotebookPen, ChevronRight } from "lucide-vue-next";
</script>

<template>
  <div class="settings-content">
    <section class="card settings-card">
      <h2 class="tagline">教材与笔记</h2>
      <div class="preference-list">
        <RouterLink to="/library?upload=1" class="preference-row">
          <FilePlus2 :size="18" aria-hidden="true" />
          <span>添加资料<small>文本 PDF、DOCX、Markdown 或 TXT，单文件不超过 25 MB。暂不识别扫描件。</small></span>
          <ChevronRight :size="16" aria-hidden="true" />
        </RouterLink>
        <RouterLink to="/library" class="preference-row">
          <BookOpen :size="18" aria-hidden="true" />
          <span>管理资料<small>无需配置模型即可检索和阅读。离线时可以搜索已缓存的原文。</small></span>
          <ChevronRight :size="16" aria-hidden="true" />
        </RouterLink>
        <RouterLink to="/library?tab=wiki" class="preference-row">
          <NotebookPen :size="18" aria-hidden="true" />
          <span>个人 Wiki<small>查看和编辑学习笔记。</small></span>
          <ChevronRight :size="16" aria-hidden="true" />
        </RouterLink>
      </div>
    </section>
    <section class="card settings-card">
      <h2 class="tagline">离线知识包</h2>
      <p class="caption">用于交换有权分发的校园资料。导入后的内容需要审核发布，才会参与问答。</p>
      <details>
        <summary>查看导入步骤</summary>
        <p>仅适用于已初始化的个人工作区。先关闭本机服务，在 backend 目录中运行下面的命令。请将 campus.zip 替换为实际包路径，包文件需放在工作区与前端目录之外。</p>
        <p>先检查内容与冲突，确认后再执行第二行。</p>
        <pre>python -m app.cli package import campus.zip --dry-run
python -m app.cli package import campus.zip</pre>
        <p>相同内容会跳过，同名冲突请先核对。重新启动服务后，前往知识库审核待发布的版本。</p>
      </details>
      <RouterLink class="text-link" to="/library/govern">查看文档与版本</RouterLink>
    </section>
  </div>
</template>
