<script setup lang="ts">
import {computed,ref,shallowRef,nextTick,watch,onMounted,onBeforeUnmount} from 'vue'
import {useRoute,useRouter} from 'vue-router'
import {ArrowLeft,Search,Star,X,Navigation,Layers,Plus,Minus,RotateCcw,Maximize2,Minimize2,ChevronUp,ChevronDown,ChevronRight,MapPin,Expand,BookOpen,Sparkles,Map,Clock3} from 'lucide-vue-next'
import {type TimelineCourseBlock as Course} from '../utils/timeline'
import {resolvePlace,searchPlaces,named,category,type Place} from './catalog'
import {useCampusPreferences,zones,categories,type Zone} from './preferences'
import {entries,type Frame,type ViewMode} from './views'
import {vLens} from './lens'

const props=defineProps<{full:boolean;selected?:Course;next?:Course;courses:Course[];date:string}>()
const emit=defineEmits<{choose:[course:Course];expand:[place?:string];detail:[course:Course]}>()
const prefs=useCampusPreferences(),router=useRouter(),route=useRoute()
const host=ref<HTMLElement>(),root=ref<HTMLElement>(),input=ref<HTMLInputElement>(),side=ref<HTMLElement>()
const defaultZone=()=>prefs.remember&&prefs.lastZone||prefs.zone
const zone=ref<Zone>(defaultZone()),mode=ref<ViewMode>(prefs.top?'top':'area')
const current=shallowRef<Place>(),second=shallowRef<Place>()
const panel=ref<'search'|'detail'|'layers'|''>(''),query=ref(''),index=ref(0)
const status=ref('loading'),heading=ref(0),width=ref(0),height=ref(0),sheet=ref(0),collapsed=ref(false),immersive=ref(false)
const courseLayer=ref(true),starLayer=ref(false),restore=ref(true)
const mobile=computed(()=>width.value<850)
const hasError=computed(()=>!!status.value&&status.value!=='loading')
const calendar=computed(()=>props.courses.map(c=>({c,p:resolvePlace(c.location)})))
const here=computed(()=>calendar.value.filter(v=>current.value&&v.p===current.value))
const hasTimeline=computed(()=>props.courses.length>0&&!immersive.value)
const favorite=computed(()=>!!current.value&&prefs.favorites.includes(current.value.name))
const hits=computed(()=>{
  const q=query.value.trim()
  const results=searchPlaces(q)
  const rooms=q?calendar.value.filter(v=>v.p&&v.c.location?.toLowerCase().includes(q.toLowerCase())).map(v=>v.p!):[]
  const first=q?rooms:[...prefs.favorites,...prefs.recent].flatMap(n=>named.get(n)||[])
  return [...new Set([...first,...results])]
})
const view=computed<Frame>(()=>{
  const opened=props.full&&panel.value&&!immersive.value
  const wide=opened&&!mobile.value,short=opened&&mobile.value
  return {
    zone:zone.value,full:props.full,target:current.value,second:second.value,mode:mode.value,
    left:wide?352:0,top:props.full&&!immersive.value?(width.value<720?120:78):0,
    right:props.full&&!immersive.value?68:0,
    bottom:short?sheet.value:props.full&&hasTimeline.value?(collapsed.value?65:110):0,
    homeLeft:!props.full&&width.value>=720?Math.min(425,width.value*.355):0,
    marks:props.full?[...new Set([...(courseLayer.value?calendar.value.flatMap(v=>v.p?.name||[]):[]),...(starLayer.value?prefs.favorites:[])])]:[],
    remembered:restore.value&&prefs.remember&&props.full?prefs.views[zone.value]:undefined
  }
})
let engine:ReturnType<typeof import('./scene').createScene>|undefined
let active=true,ro:ResizeObserver|undefined,flip:Animation|undefined
async function mount(){
  engine?.dispose();engine=undefined;status.value='loading'
  try {
    const mod=await import('./scene')
    if(!active||!host.value)return
    engine=mod.createScene(host.value,prefs,{
      heading:n=>heading.value=n,status:s=>status.value=s,
      select:(p,near)=>{
        if(!props.full){if(p)emit('expand',p.name);return}
        if(!p){close();return}
        locate(p,near?'near':'area')
      }
    })
    engine.update(view.value)
  } catch {status.value='此设备无法使用 WebGL 2'}
}
function changeZone(z:Zone,remember=true){
  zone.value=z;current.value=second.value=undefined
  mode.value=prefs.top?'top':'area';panel.value='';query.value='';restore.value=remember
  if(props.full&&prefs.remember)prefs.lastZone=z
}
function locate(p:Place,kind:ViewMode='area',record=true){
  current.value=p;zone.value=p.zone;second.value=undefined;mode.value=kind
  restore.value=false;panel.value=props.full?'detail':'';query.value=''
  if(props.full&&record){
    prefs.recent=[p.name,...prefs.recent.filter(n=>n!==p.name)].slice(0,12)
    if(prefs.remember)prefs.lastZone=zone.value
  }
}
function selectCourse(c:Course){
  emit('choose',c)
  const p=resolvePlace(c.location)
  if(p)locate(p)
  else{close();emit('detail',c)}
}
function reset(){
  changeZone(props.full?zone.value:resolvePlace(props.selected?.location)?.zone||defaultZone(),false)
  if(!props.full&&props.selected) syncTarget()
  nextTick(()=>engine?.reset())
}
function close(){
  if(panel.value==='search'||panel.value==='layers'){
    panel.value=current.value?'detail':'';query.value='';input.value?.blur();return
  }
  panel.value='';current.value=second.value=undefined;mode.value='area';restore.value=false
}
function syncTarget(){
  const direct=props.full?named.get(String(route.query.place))||resolvePlace(String(route.query.location||'')):undefined
  const p=direct||(!props.full?resolvePlace(props.selected?.location):undefined)
  if(p)locate(p,'area',false)
  else changeZone(defaultZone())
}
function back(){
  if(immersive.value){immersive.value=false;return}
  if(['/today','/timetable'].includes(String(history.state?.back).split('?')[0]))router.back()
  else void router.push('/today')
}
function openSearch(){
  immersive.value=false;panel.value='search';index.value=0
  nextTick(()=>input.value?.focus())
}
function toggleStar(){
  if(current.value)prefs.favorites=favorite.value?prefs.favorites.filter(n=>n!==current.value!.name):[current.value.name,...prefs.favorites]
}
const adjacent=computed(()=>{
  const i=calendar.value.findIndex(v=>v.c===props.selected)
  if(i<0||!calendar.value[i].p)return []
  return [i-1,i+1].filter(j=>calendar.value[j]?.p).map(j=>{
    const other=calendar.value[j],a=calendar.value[Math.min(i,j)].c.endMinutes,b=calendar.value[Math.max(i,j)].c.startMinutes
    const p=calendar.value[i].p!
    return {...other,prev:j<i,same:p===other.p,cross:(p.zone==='X')!==(other.p?.zone==='X'),gap:a!=null&&b!=null?b-a:null}
  })
})
function pair(p:Place){
  const base=resolvePlace(props.selected?.location)
  if(!base||(base.zone==='X')!==(p.zone==='X'))return
  locate(base)
  if(base.zone!==p.zone)zone.value='AB'
  second.value=p;mode.value='pair'
}
function key(e:KeyboardEvent){
  if(!props.full&&!root.value?.contains(e.target as Node))return
  if(document.querySelector('.el-overlay:not([style*="display: none"])')||e.isComposing)return
  const k=e.key
  if(props.full&&(e.ctrlKey||e.metaKey)&&k.toLowerCase()==='k'){e.preventDefault();openSearch();return}
  if(e.ctrlKey||e.metaKey||e.altKey)return
  if(k==='Escape'&&props.full){if(panel.value&&!immersive.value)close();else back();e.preventDefault();return}
  if(e.target===input.value){
    if(k==='Enter'&&hits.value[index.value]){locate(hits.value[index.value]);input.value?.blur()}
    else if(['ArrowDown','ArrowUp'].includes(k)){
      const n=hits.value.length||1
      index.value=(index.value+(k==='ArrowDown'?1:-1)+n)%n
      nextTick(()=>document.querySelector('.place-row.cursor')?.scrollIntoView({block:'nearest'}))
    }else return
  } else if((e.target as HTMLElement)?.matches('input,textarea,select'))return
  else if(k==='Home')reset()
  else if(k==='+'||k==='=')engine?.zoomBy(1.3)
  else if(k==='-')engine?.zoomBy(.77)
  else if(k.startsWith('Arrow'))engine?.turn(k==='ArrowLeft'?-.16:k==='ArrowRight'?.16:0,k==='ArrowUp'?-.1:k==='ArrowDown'?.1:0)
  else return
  e.preventDefault()
}
function drag(e:PointerEvent){
  const t=e.currentTarget as HTMLElement
  t.setPointerCapture(e.pointerId)
  const y=e.clientY,h=sheet.value
  t.onpointermove=ev=>sheet.value=Math.min(height.value*.72,Math.max(114,h+y-ev.clientY))
  t.onpointerup=t.onpointercancel=()=>{t.onpointermove=null;if(sheet.value<135)close()}
}
function dimensions(){
  if(!host.value)return
  width.value=host.value.clientWidth;height.value=host.value.clientHeight
  sheet.value=Math.min(height.value*.43,365)
}
watch(()=>props.full,async full=>{
  const before=root.value?.getBoundingClientRect()
  immersive.value=false;syncTarget()
  await nextTick();dimensions()
  const after=root.value?.getBoundingClientRect()
  if(root.value&&before&&after&&after.width&&prefs.cameraMotion&&document.documentElement.dataset.motion!=='off'&&!window.matchMedia?.('(prefers-reduced-motion:reduce)').matches){
    flip?.cancel()
    flip=root.value.animate([{transformOrigin:'top left',transform:'translate('+(before.x-after.x)+'px,'+(before.y-after.y)+'px) scale('+before.width/after.width+','+before.height/after.height+')',borderRadius:full?'32px':'0'},{transformOrigin:'top left',transform:'none'}],{duration:420,easing:'cubic-bezier(.2,.8,.2,1)'})
  }
})
watch(()=>props.selected,()=>{if(!props.full)syncTarget()})
watch(()=>route.query.place,()=>{if(props.full)syncTarget()})
watch(view,v=>engine?.update(v),{flush:'post'})
watch(()=>[prefs.density,prefs.layers.join(',')],()=>engine?.update(view.value))
watch(query,()=>index.value=0)
watch(immersive,yes=>{if(!yes&&document.fullscreenElement===root.value)void document.exitFullscreen().catch(()=>{})})
function fullscreen(){
  immersive.value=!immersive.value
  if(immersive.value)void root.value?.requestFullscreen?.().catch(()=>{})
}
function changed(){if(!document.fullscreenElement)immersive.value=false}
onMounted(()=>{
  dimensions();syncTarget()
  if(window.ResizeObserver&&host.value){ro=new ResizeObserver(dimensions);ro.observe(host.value)}
  window.addEventListener('keydown',key,true)
  document.addEventListener('fullscreenchange',changed)
  if(window.WebGL2RenderingContext)void mount()
  else status.value='此设备无法使用 WebGL 2'
})
onBeforeUnmount(()=>{active=false;ro?.disconnect();flip?.cancel();engine?.dispose();window.removeEventListener('keydown',key,true);document.removeEventListener('fullscreenchange',changed)})
</script>
<template>
<section ref="root" class="atlas" :class="{whole:full,quiet:immersive}" :data-zone="zone" :data-state="status||'ready'" :data-place="current?.name" @pointerdown.capture="flip?.cancel()">
  <div ref="host" class="atlas-view" v-show="!hasError"></div>
  <img v-if="hasError" alt="校园模型静态预览" class="preview" :src="'/assets/campus/'+({A:'a',B:'b',AB:'honghe',X:'xinghu'}[zone])+'.webp'">
  <div v-if="status" class="loading-map" role="status">{{hasError?status+'，当前为静态总览':'正在载入校园…'}} <button v-if="hasError" class="map-btn" @click="mount">重试</button></div>
  <template v-if="!full">
    <slot/>
    <div class="atlas-home-actions" v-lens>
      <button class="map-btn" title="复位视角" @click="reset"><RotateCcw :size="16"/></button>
      <button class="map-btn" @click="emit('expand',current?.name)"><Expand :size="16"/> {{zones[zone]}}</button>
    </div>
  </template>
  <template v-else-if="!immersive">
    <div class="atlas-search" v-lens>
      <button class="map-btn" title="返回" @click="back"><ArrowLeft :size="20"/></button>
      <Search :size="17"/>
      <input ref="input" aria-label="搜索校园地点" placeholder="搜索校园、教室或楼栋" v-model="query" @focus="openSearch" @click="openSearch" @input="panel='search'" role="combobox" :aria-expanded="panel==='search'" aria-controls="locations" :aria-activedescendant="'loc-'+index">
      <button v-if="panel" class="map-btn" title="关闭面板" @click="close"><X :size="17"/></button>
      <kbd v-else>Ctrl K</kbd>
    </div>
    <div v-lens class="zone-tabs" :style="{'--slot':Object.keys(zones).indexOf(zone)}">
      <i aria-hidden="true"/>
      <button class="map-btn" v-for="(label,z) in zones" :key="z" :aria-pressed="z===zone" @click="changeZone(z)">{{label}}</button>
    </div>
    <select class="zone-select" aria-label="切换校区" :value="zone" @change="changeZone(($event.target as HTMLSelectElement).value as Zone)">
      <option v-for="(label,z) in zones" :key="z" :value="z">{{label}}</option>
    </select>
    <div class="atlas-tools" v-lens>
      <button class="map-btn" title="朝北" @click="engine?.turn(0,0,true)"><Navigation :size="20" :style="{transform:'rotate('+(heading-45)+'deg)'}"/></button>
      <button class="map-btn" title="俯视与立体切换" @click="mode=mode==='top'?'area':'top';restore=false">{{mode==='top'?'3D':'俯视'}}</button>
      <button class="map-btn" title="地图图层" @click="panel=panel==='layers'?'':'layers'"><Layers :size="19"/></button>
      <button class="map-btn" title="放大" @click="engine?.zoomBy(1.35)"><Plus :size="20"/></button>
      <button class="map-btn" title="缩小" @click="engine?.zoomBy(1/1.35)"><Minus :size="20"/></button>
      <button class="map-btn" title="看全区" @click="reset"><RotateCcw :size="18"/></button>
      <button class="map-btn" title="沉浸模式" @click="fullscreen"><Maximize2 :size="18"/></button>
    </div>
    <Transition name="slide"><aside v-if="panel" class="map-sheet" ref="side" v-lens :style="{'--sheet':sheet+'px'}">
      <button class="drag-sheet" aria-label="展开或收起面板" @pointerdown="drag" @click="sheet=sheet>height*.55?height*.4:height*.67"></button>
      <Transition name="swap" mode="out-in"><div class="sheet-scroll" :key="panel">
      <template v-if="panel==='search'">
        <h3>{{query?'搜索结果':'收藏、最近与全部地点'}} <small>{{hits.length}}</small></h3>
        <div id="locations" role="listbox">
        <button v-for="(p,i) in hits" :key="p.name" class="place-row" :id="'loc-'+i" role="option" :aria-selected="i===index" :class="{cursor:i===index}" @click="locate(p)">
          <Star v-if="prefs.favorites.includes(p.name)" :size="16"/><Clock3 v-else-if="prefs.recent.includes(p.name)" :size="16"/><MapPin v-else :size="16"/>
          <span>{{p.name}}<small>{{zones[p.zone]}} · {{category(p)}}</small></span><ChevronRight :size="15"/>
        </button></div>
        <p v-if="!hits.length">没有找到可信位置。试试楼名或其他简称。</p>
      </template>
      <template v-else-if="panel==='layers'">
        <h3>地图图层</h3>
        <label class="layer">楼名<select v-model="prefs.density"><option value="off">关闭</option><option value="low">精简</option><option value="normal">标准</option><option value="high">详细</option></select></label>
        <label v-for="c in categories" :key="c" class="layer">{{c}}<input type="checkbox" v-model="prefs.layers" :value="c"></label>
        <label class="layer">当日上课地点<input v-model="courseLayer" type="checkbox"></label>
        <label class="layer">收藏地点<input v-model="starLayer" type="checkbox"></label>
        <p>拖动旋转，右键平移，滚轮缩放。双击近看，Home 复位，Esc 返回。</p>
        <RouterLink to="/settings/map">管理收藏与浏览记录</RouterLink>
      </template>
      <template v-else-if="current">
        <div class="place-title"><small>{{zones[current.zone]}} · {{current.kind}}</small>
          <button class="map-btn" :aria-pressed="favorite" :title="favorite?'取消收藏':'收藏地点'" @click="toggleStar"><Star :size="19" :fill="favorite?'currentColor':'none'"/></button>
        </div>
        <h2>{{current.name}}</h2><p>{{current.note}} {{current.estimated?'· 位置估算':''}}</p>
        <div class="place-actions" v-if="!hasError">
          <button v-for="(title,k) in {area:'周边',near:'近景',entry:'看入口',top:'俯视'}" :key="k" v-show="k!=='entry'||entries[current.name]" class="map-btn" :aria-pressed="mode===k" @click="mode=k;second=undefined">{{title}}</button>
        </div>
        <button v-if="current.zone==='AB'" class="map-btn" @click="locate(named.get(current.name==='B区地道口'?'A、B区地下通道':'B区地道口')!,'entry')">查看另一端 <ChevronRight :size="16"/></button>
        <template v-if="here.length">
          <h3>{{date.slice(5)}} · 这里的课程</h3>
          <template v-for="{c} in here" :key="c.key">
            <button class="place-row" @click="emit('detail',c)"><span>{{c.course_name}}<small>{{c.startTime||c.sectionLabel}} · {{c.location}}</small></span><ChevronRight :size="16"/></button>
            <div class="place-actions">
              <RouterLink :to="{path:'/library',query:{course:c.course_name}}"><BookOpen :size="14"/> 资料</RouterLink>
              <RouterLink :to="{path:'/assistant',query:{scope:'personal',q:'请根据已导入资料帮我预习《'+c.course_name+'》。'}}"><Sparkles :size="14"/> 预习</RouterLink>
            </div>
          </template>
          <template v-if="here.some(v=>v.c===selected)">
            <div v-for="a in adjacent" :key="a.c.key" class="adjacent">
              <small>{{a.prev?'上一节':'下一节'}} · {{a.p?.name}} {{a.gap!=null&&a.gap>=0?' · 间隔 '+a.gap+' 分钟':''}}</small>
              <button v-if="!a.same&&!a.cross" class="map-btn" @click="pair(a.p!)">两楼同框</button>
              <span v-else>{{a.cross?'需换校区':'同一楼栋'}}</span>
              <button v-if="a.p?.zone!==current.zone&&!a.cross" class="map-btn" @click="locate(named.get('A、B区地下通道')!)">时光隧道</button>
            </div>
          </template>
        </template>
        <p v-else-if="courses.length">{{date.slice(5)}} 在这里没有课程</p>
        <button class="map-btn" @click="reset"><Map :size="16"/> 看全区</button>
      </template>
      </div></Transition>
    </aside></Transition>
    <div v-if="hasTimeline&&(!mobile||!panel)" class="map-timeline" v-lens>
      <button v-if="next" class="map-btn" @click="selectCourse(next)">回到本节或下一节</button>
      <div v-if="!collapsed" class="map-classes">
        <button v-for="{c} in calendar" :key="c.key" class="map-btn" :aria-pressed="c===selected" @click="selectCourse(c)">
          <span>{{c.course_name}}<small>{{c.startTime||c.sectionLabel}} · {{c.location||'地点待确认'}}</small></span>
        </button>
      </div>
      <button class="map-btn" title="展开或收起课程" @click="collapsed=!collapsed"><component :is="collapsed?ChevronUp:ChevronDown" :size="18"/></button>
    </div>
  </template>
  <button v-else v-lens class="exit-full map-btn" title="退出沉浸模式" @click="fullscreen"><Minimize2 :size="19"/></button>
  <a v-if="full&&!immersive" class="credit" href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">© OpenStreetMap contributors · ODbL</a>
</section>
</template>
<style src="./atlas.css"></style>
