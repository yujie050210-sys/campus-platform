import raw from './places.json'
import spelling from './spelling.json'
import type {Zone} from './preferences'

export type Place = Omit<typeof raw[number],'zone'> & {zone:Zone; noPin?:boolean}
export const places = raw as Place[]
export const named = new Map(places.map(p=>[p.name,p]))
const extra:Record<string,string>={
  '知津楼':'知津 zjl zhijin', '恪勤楼':'恪勤 kql keqin', '知膳楼':'一二食堂 ershitang est',
  '三食堂':'sst sanshitang','星湖演奏厅':'演奏厅 yzt yanzouting','A、B区地下通道':'时光隧道 shiguangsuidao sgsd A区地道口',
  '弘文馆':'星湖图书馆','博文馆':'红河图书馆','知味苑':'红河B区食堂'
}
export function category(p:Place) {
  if (/知膳楼|三食堂|知味苑/.test(p.name)) return '食堂'
  if (/博文馆|弘文馆/.test(p.name)) return '图书馆'
  return ({教学科研:'教学',学生社区:'宿舍',居住区:'宿舍',运动场馆:'运动',校门:'校门'} as Record<string,string>)[p.kind] || '公共服务'
}
const norm=(s:string)=>s.normalize('NFKC').toLowerCase().replace(/[\s·、-]/g,'')
const catalog=places.map(p=>{
  const words=[p.name,...(p.alias+' '+(extra[p.name]||'')).split(/\s+/),...(spelling[p.name as keyof typeof spelling]||[])].map(norm).filter(w=>w.length>1)
  return {p,words}
})
// Exact course matching stays separate from fuzzy search. Never guess an ambiguous classroom.
export function resolvePlace(location?:string|null):Place|undefined {
  if(!location||/线上|网络|在线|待定|待确认/.test(location))return
  const input=norm(location)
  const zone=/星湖/.test(input)?'X':/红河b区/.test(input)?'B':/红河a区/.test(input)?'A':''
  const key=input.replace(/^(?:红河|星湖)(?:校区)?(?:[ab]区)?/,'')
  const allowed=catalog.filter(({p})=>!zone||zone===p.zone)
  const exact=allowed.filter(({p})=>norm(p.name)===input)
  if(exact.length===1)return exact[0].p
  if(['图书馆','食堂','学生食堂','西门','校医院','田径场','风雨球场','篮球场'].includes(key)&&!zone&&!input.includes('红河')) return
  const matches=allowed.filter(({p,words})=> (!input.includes('红河')||p.zone!=='X') && words.some(w=>
    [input,key].some(s=>s===w||(s.startsWith(w)&&/^(?:[a-z]区?)?\d{2,5}(?:教室|室)?$/.test(s.slice(w.length))))))
  return matches.length===1?matches[0].p:undefined
}
export function searchPlaces(text:string) {
  const q=norm(text)
  if(!q) return places
  const exact=resolvePlace(text)
  return catalog.map(({p,words})=>{
    let score=p===exact?9:words.includes(q)?8:words.some(w=>w.startsWith(q))?6:words.some(w=>w.includes(q))?4:category(p).includes(q)?3:0
    if(!score&&q.length>1&&words.some(w=>{let i=0;for(const ch of w)if(q[i]===ch)i++;return i===q.length}))score=1
    return {p,score}
  }).filter(v=>v.score>0).sort((a,b)=>b.score-a.score).map(v=>v.p)
}
