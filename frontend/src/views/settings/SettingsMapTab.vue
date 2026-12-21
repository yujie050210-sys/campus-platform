<script setup lang="ts">
import { ElMessageBox } from "element-plus";
import { useCampusPreferences, categories as layers } from "../../campus/preferences";
import { getAuthSessionGen } from "../../offline/network";

const prefs = useCampusPreferences();

async function clearRecent() {
  const gen = getAuthSessionGen();
  try {
    await ElMessageBox.confirm("将清空本工作区的最近浏览地点。收藏地点会保留。", "清空最近浏览？", {
      confirmButtonText: "清空记录", cancelButtonText: "取消", type: "warning",
    });
    if (getAuthSessionGen() === gen) prefs.recent = [];
  } catch { /* 已取消 */ }
}
</script>

<template>
  <div class="settings-content">
    <section class="card settings-card">
      <div class="row-between">
        <h2 class="tagline">打开校园时</h2>
        <RouterLink to="/campus" class="text-link">浏览校园</RouterLink>
      </div>
      <p class="caption">地图偏好、地点收藏与最近浏览按工作区保存在当前浏览器中，不跨浏览器同步。</p>
      <div class="preference-list">
        <label class="preference-row"><span>记住上次浏览</span><input v-model="prefs.remember" type="checkbox" role="switch" /></label>
        <label class="preference-row">
          <span>常用校区<small>从课程或搜索进入时，优先显示目标建筑。</small></span>
          <select v-model="prefs.zone" class="input" :disabled="prefs.remember">
            <option value="AB">红河全景</option><option value="A">红河 A 区</option>
            <option value="B">红河 B 区</option><option value="X">星湖</option>
          </select>
        </label>
        <label class="preference-row"><span>默认俯视<small>关闭后使用立体视角。</small></span><input v-model="prefs.top" type="checkbox" role="switch" /></label>
        <label class="preference-row"><span>镜头过渡动画</span><input v-model="prefs.cameraMotion" type="checkbox" role="switch" /></label>
      </div>
    </section>
    <section class="card settings-card">
      <h2 class="tagline">建筑标注</h2>
      <label class="preference-row">
        <span>楼名密度</span>
        <select v-model="prefs.density" class="input">
          <option value="off">关闭</option><option value="low">精简</option>
          <option value="normal">标准</option><option value="high">详细</option>
        </select>
      </label>
      <div class="campus-layers" role="group" aria-label="显示的地点类别">
        <label v-for="layer in layers" :key="layer" class="checkline">
          <input v-model="prefs.layers" type="checkbox" :value="layer" />{{ layer }}
        </label>
      </div>
    </section>
    <section class="card settings-card">
      <h2 class="tagline">画面质量</h2>
      <div class="preference-list">
        <label class="preference-row">
          <span>渲染精度</span>
          <select v-model="prefs.quality" class="input">
            <option value="low">流畅</option><option value="normal">均衡</option><option value="high">高清</option>
          </select>
        </label>
        <label class="preference-row"><span>建筑阴影</span><input v-model="prefs.shadows" type="checkbox" role="switch" /></label>
        <label class="preference-row"><span>抗锯齿</span><input v-model="prefs.antialias" type="checkbox" role="switch" /></label>
      </div>
    </section>
    <section class="card settings-card">
        <div class="preference-row">
          <span>最近浏览<small>{{ prefs.recent.length }} 个地点</small></span>
          <button type="button" class="btn btn-secondary" :disabled="!prefs.recent.length" @click="clearRecent">清空记录</button>
        </div>
    </section>
  </div>
</template>
<style scoped>
.campus-layers { display: grid; grid-template-columns: repeat(auto-fit, minmax(112px, 1fr)); gap: 10px; }
</style>
