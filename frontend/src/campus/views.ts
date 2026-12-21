import type { Place } from './catalog'
import type { Zone } from './preferences'
export type Shot=[number,number,number,number,number,number,number]
export const overview:Record<Zone,Shot>={
  A:[0,8,46,220,943,1120,1145],B:[848,8,-456,130,711,860,727],
  AB:[331,9,-111,325,1345,1450,1960],X:[5,5,-12,170,1030,1200,1550],
}
export const entries:Record<string,Shot>={
  知津楼:[34,6,-90,125,39,19,75],恪勤楼:[-69,8,214,150,53,-31,83],
  知膳楼:[-189,3,-65,-136,49,25,47],地下商城入口:[-191,0,-50,-78,112,117,39],
  'A、B区地下通道':[516,-1,-272,-15,7,20,24],B区地道口:[547,0,-336,0,10,-31,34],
  星湖演奏厅:[-608,5,180,95,77,310,40],知味苑:[875,6,-516,160,121,427,69],
  三食堂:[-289,5,21,380,99,32,76],星湖中琴房:[-565,5,103,-129,102,312,70],
  '7号门 · 北门':[549,5,-464,-295,110,-66,36]
}
export type ViewMode='area'|'entry'|'near'|'top'|'pair'
export interface Frame {
  zone:Zone; target?:Place;second?:Place;mode:ViewMode;full:boolean;marks:string[];
  left:number;bottom:number;top:number;right:number;remembered?:number[];homeLeft:number
}
export function shot(frame:Frame):Shot{
  const {target:p,second:b,mode,zone}=frame
  if(!p){
    if(frame.remembered?.length===7&&frame.remembered.every(Number.isFinite))return frame.remembered as Shot
    return overview[zone]
  }
  if(mode==='pair'&&b)return [(p.x+b.x)/2,10,-(p.y+b.y)/2,90,1100,460,Math.hypot(p.x-b.x,p.y-b.y)+Math.max(135,p.size,b.size)*1.5]
  if(mode==='entry'&&entries[p.name])return entries[p.name]
  if(['蜜雪冰城','正新鸡排'].includes(p.name))return [-331,3.7,-3,-16,5,-1,32]
  if(['瑞幸咖啡','文理商场'].includes(p.name))return [-310,5,-13,-10,133,-380,57]
  const dir=entries[p.name]?.slice(3,6)||[320,820,1000]
  const near=mode==='near'||!frame.full
  const width=Math.max(near?60:130,p.size*(near?1.12:1.82))
  if(p.name==='知津楼')return [0,10,-84,1240,near?550:910,near?270:480,near?222:345]
  return [p.x,p.z*.45,-p.y,dir[0],Math.max(dir[1],Math.hypot(dir[0],dir[2])*(near?.56:.98)),dir[2],width]
}
