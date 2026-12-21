import { defineStore } from 'pinia'
import { reactive, watch } from 'vue'
import { useAuth } from '../stores/auth'

export const zones = { A: '红河 A 区', B: '红河 B 区', AB: '红河全景', X: '星湖校区' }
export type Zone = keyof typeof zones
export const categories = ['教学','宿舍','食堂','图书馆','运动','公共服务','校门']
export const modules = ['课程','待办','学习','常用地点']
export const starts = ['/today','/timetable','/plans','/campus','/assistant','/insights','/library']
const defaults = () => ({
  start: '/today', zone: 'A' as Zone, top: false, density:'normal' as 'off'|'low'|'normal'|'high',
  quality:'normal' as 'low'|'normal'|'high', shadows:true, antialias:true, cameraMotion:true, remember:false,
  favorites: [] as string[], recent: [] as string[], layers: [...categories], modules:[...modules],
  glass:72, contrast:false, views: {} as Partial<Record<Zone,number[]>>, lastZone:'' as Zone|'',
  materials: {} as Record<string,number[]>, reading: [] as number[]
})
export function localKey() {
  const auth = useAuth()
  return auth.workspaceId && auth.generation ? 'campus.map.v1.'+auth.workspaceId+'.'+auth.generation : ''
}
function read(key:string) {
  const state=defaults()
  if(!key) return state
  try {
    const src=JSON.parse(localStorage.getItem(key)||'{}')
    for(const [k,v] of Object.entries(state)) {
      if(!Object.hasOwn(src,k) || src[k]==null || typeof src[k]!==typeof v || Array.isArray(v)!==Array.isArray(src[k])) continue
      Reflect.set(state,k,src[k])
    }
    if(!starts.includes(state.start)) state.start='/today'
    if(!Object.hasOwn(zones,state.zone)) state.zone='A'
    if(state.lastZone&&!Object.hasOwn(zones,state.lastZone)) state.lastZone=''
    state.modules=state.modules.filter(m=>modules.includes(m))
    state.glass=Math.max(0,Math.min(100,state.glass))
  } catch { return defaults() }
  return state
}
const useLocal=defineStore('campus-preferences',()=>{
  const prefs=reactive(defaults())
  let current='', switching=false
  watch(localKey,key=>{
    switching=true
    current=key
    Object.assign(prefs,read(key))
    switching=false
  },{immediate:true,flush:'sync'})
  watch(prefs,()=>{
    if(switching||!current||current!==localKey()) return
    try {localStorage.setItem(current,JSON.stringify(prefs))} catch {console.warn('本地存储空间不足，校园偏好未写入')}
  },{flush:'sync'})
  return {prefs}
})
export const useCampusPreferences=()=>useLocal().prefs
export function resetCampusPreferences(){
  const {favorites,recent,materials,reading}=useCampusPreferences()
  Object.assign(useCampusPreferences(), defaults(),{favorites,recent,materials,reading})
}
