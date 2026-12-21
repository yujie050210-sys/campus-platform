import * as T from 'three'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { category, named, places, type Place } from './catalog'
import { overview, shot, type Frame, type Shot } from './views'
import type { useCampusPreferences } from './preferences'

type Options=ReturnType<typeof useCampusPreferences>
const vec=(x:number,y:number,z:number)=>new T.Vector3(x,y,z)
const point=(p:Place)=>vec(p.x,p.z,-p.y)
type Surface=T.Mesh<T.BufferGeometry,T.MeshStandardMaterial>
function release(scene:T.Object3D){
  scene.traverse(o=>{
    if(o instanceof T.Mesh){o.geometry.dispose();o.material.dispose()}
  })
}

export function createScene(host:HTMLElement,prefs:Options,events:{
  select:(place?:Place,near?:boolean)=>void;status:(value:string)=>void;heading:(n:number)=>void
}){
  const r=new T.WebGLRenderer({alpha:true,antialias:prefs.antialias,powerPreference:'high-performance'})
  const canvas=r.domElement
  canvas.setAttribute('aria-label','校园三维视图，拖动旋转，右键平移，滚轮缩放，Home 复位')
  canvas.tabIndex=0
  host.prepend(canvas)
  r.shadowMap.enabled=prefs.shadows&&prefs.quality!=='low'
  r.shadowMap.type=T.PCFShadowMap
  r.shadowMap.autoUpdate=false
  const scene=new T.Scene(),sun=new T.DirectionalLight(0xfff4e2,2.25)
  sun.castShadow=true
  const res=prefs.quality==='high'?4096:2048
  sun.shadow.mapSize.set(res,res)
  sun.shadow.bias=-.00024;sun.shadow.normalBias=.15
  scene.add(new T.HemisphereLight(0xf1f7ff,0xfff3de,1.55),sun,sun.target)
  const camera=new T.OrthographicCamera(-1,1,1,-1,.1,6800)
  camera.position.set(0,1100,1700)
  const ctrl=new OrbitControls(camera,canvas)
  ctrl.minPolarAngle=.007;ctrl.maxPolarAngle=1.37
  ctrl.enableDamping=true;ctrl.dampingFactor=.19;ctrl.zoomToCursor=true;ctrl.zoomSpeed=.85
  const ray=new T.Raycaster()
  let sceneModel:T.Group|undefined, surfaces:Surface[]=[], activeFile='', requested='', abort:AbortController|undefined
  let running=0, disposed=false, moving=false, manual=false, hover='', hoverAt=0
  let state:Frame, W=0,H=0,offset=0,vertical=0,span=1
  let anim:((now:number)=>void)|undefined, rememberTimer=0
  const anchors=new Map<Place,HTMLButtonElement>()
  const reduced=()=>document.documentElement.dataset.motion==='off'||!prefs.cameraMotion||matchMedia('(prefers-reduced-motion:reduce)').matches
  const show=(p:Place)=>state.zone==='AB'?p.zone!=='X':p.zone===state.zone
  function paint(){
    for(const o of surfaces){
      const key=o.userData.place
      const highlighted=key&&(key===state.target?.name||key===state.second?.name)
      o.material.emissive.setHex(highlighted?0x164787:key&&key===hover?0x28445b:key&&state.marks.includes(key)?0x092a49:0)
      o.material.emissiveIntensity=highlighted&&state.mode==='entry'?.12:.52
    }
    invalidate()
  }
  function label(){
    const {target,second,left,right,top,bottom,marks}=state
    if(!state.full) {anchors.forEach(el=>el.hidden=true);return}
    const rank=(p:Place)=>p===target?-10:p===second?-9:marks.includes(p.name)?-8:
      ['知津楼','恪勤楼','博文馆','三食堂','观云湖','知味苑','星湖广场','镜湖楼','星湖演奏厅','格物楼','A、B区地下通道'].includes(p.name)?-3:
      p.kind==='教学科研'?-2:0
    const candidates=places.filter(p=>show(p)&&!p.noPin&&
      (p===target||p===second||marks.includes(p.name)||(prefs.layers.includes(category(p))&&prefs.density!=='off')))
      .sort((a,b)=>rank(a)-rank(b)||b.size-a.size)
    const boxes:number[][]=[],visible=new Set<Place>()
    const limit=Math.max(2,Math.min(25,Math.round((W-left-right)/120*(prefs.density==='high'?1.6:prefs.density==='low'?.5:1)*Math.min(2,900/span))))
    for(const p of candidates){
      const active=p===target||p===second, important=active||marks.includes(p.name)
      if(!important&&boxes.length>=limit)break
      if(state.mode==='entry'&&active)continue
      const v=point(p).project(camera)
      const x=Math.round((v.x+1)*W/2),y=Math.round((1-v.y)*H/2)-12
      let el=anchors.get(p)
      const hw=(p.name.length*13+28)/2
      if(v.z < -1||v.z>1||x-hw<left+7||x+hw>W-right-7||y<top+38||y>H-bottom-6) continue
      if(boxes.some(b=>Math.abs(b[0]-x)<hw+b[2]+(el&&!el.hidden?5:12)&&Math.abs(b[1]-y)<39))continue
      if(!important&&span<390&&p.z<9){
        ray.setFromCamera(new T.Vector2(v.x,v.y),camera)
        const hit=ray.intersectObjects(surfaces,false)[0]
        if(hit&&hit.object.userData.place!==p.name&&hit.point.y>p.z+4)continue
      }
      if(!el){
        el=document.createElement('button')
        el.type='button';el.className='map-pin'
        el.textContent=p.name;el.setAttribute('aria-label','定位'+p.name)
        el.onclick=()=>events.select(p)
        host.append(el);anchors.set(p,el)
      }
      el.hidden=false;el.classList.toggle('picked',active);el.classList.toggle('marked',important)
      el.style.transform='translate3d('+x+'px,'+y+'px,0) translate(-50%,-100%)'
      visible.add(p);boxes.push([x,y,hw])
    }
    anchors.forEach((el,p)=>{if(!visible.has(p))el.hidden=true})
  }
  function draw(now:number){
    running=0
    if(disposed||!state||!sceneModel||!W||!H)return
    if(anim)anim(now)
    else if(ctrl.update())invalidate()
    const near=state.mode==='entry'&&state.target?.name==='三食堂'&&!manual?Math.max(.1,camera.position.distanceTo(ctrl.target)-12):.1
    if(camera.near!==near){camera.near=near;camera.updateProjectionMatrix()}
    camera.updateMatrixWorld()
    span=W/camera.zoom
    r.render(scene,camera)
    label()
    events.heading((state.zone==='X'?34:-90)+T.MathUtils.radToDeg(ctrl.getAzimuthalAngle()))
    if(anim)invalidate()
  }
  function invalidate(){if(!disposed&&!running)running=requestAnimationFrame(draw)}
  function measure(){
    W=host.clientWidth;H=host.clientHeight
    if(!W||!H)return
    const ratio=Math.min(devicePixelRatio,prefs.quality==='low'?1:prefs.quality==='high'?2:1.5)
    if(canvas.width!==Math.floor(W*ratio)||canvas.height!==Math.floor(H*ratio)){
      r.setPixelRatio(ratio);r.setSize(W,H,false)
    }
    camera.left=-W/2;camera.right=W/2;camera.top=H/2;camera.bottom=-H/2
    ctrl.minZoom=Math.min(W,H*1.6)/3200;ctrl.maxZoom=W/16
  }
  function projection(){
    camera.setViewOffset(W,H,-offset,vertical,W,H)
    camera.updateProjectionMatrix()
  }
  function shadow(){
    const [x,y,z,,,,width]=overview[state.zone]
    const d=width*.63
    sun.target.position.set(x,y,z);sun.position.set(x-609,y+1200,z+520)
    Object.assign(sun.shadow.camera,{left:-d,right:d,top:d,bottom:-d,near:1,far:3350})
    sun.shadow.camera.updateProjectionMatrix();r.shadowMap.needsUpdate=true
  }
  function filter(){
    if(!sceneModel)return
    surfaces=[]
    sceneModel.traverse(o=>{
      if(!(o instanceof T.Mesh))return
      o.visible=!o.userData.detached&&(state.zone==='AB'||o.userData.zone===state.zone)
      if(o.visible&&o.userData.place)surfaces.push(o as Surface)
    })
    shadow();paint()
  }
  function frameTo(s:Shot,instant=false){
    measure()
    if(!W||!H)return
    const {left,bottom,right,top,full,homeLeft}=state
    const [x,y,z,a,b,c,width]=s
    const center=vec(x,y,z), dir=vec(a,b,c).normalize()
    if(state.mode==='top')dir.set(0,1,.012).normalize()
    const usable=Math.max(W*.22,W-left-right-homeLeft)
    const newZoom=Math.min(usable,Math.max(120,H-top-bottom)*(full?1.65:2.15))/width
    const zoom=T.MathUtils.clamp(newZoom,ctrl.minZoom,ctrl.maxZoom)
    const dx=(left+homeLeft-right)/2,dy=(top-bottom)/2
    const start=ctrl.target.clone(),eye=camera.position.clone().sub(start).normalize()
    const z0=camera.zoom,ox=offset,oy=vertical,t0=performance.now()
    const arc=Math.min(1,start.distanceTo(center)/500)
    manual=false
    ctrl.enableDamping=false;ctrl.update();ctrl.enableDamping=!reduced()
    anim=(now)=>{
      const p=instant||reduced()?1:T.MathUtils.clamp((now-t0)/(410+arc*260),0,1)
      const t=p*p*(3-2*p)
      ctrl.target.lerpVectors(start,center,t)
      camera.position.lerpVectors(eye,dir,t).normalize().multiplyScalar(2450).add(ctrl.target)
      camera.zoom=z0*Math.pow(zoom/z0,t)/(1+Math.sin(Math.PI*t)*arc*1.6)
      offset=ox+(dx-ox)*t;vertical=oy+(dy-oy)*t
      projection();ctrl.update()
      if(p>=1)anim=undefined
    }
    anim(t0);invalidate()
  }
  function remember(){
    clearTimeout(rememberTimer)
    if(!state.full||!prefs.remember||!manual)return
    rememberTimer=window.setTimeout(()=>{
      if(disposed||!manual)return
      prefs.views[state.zone]=[...ctrl.target.toArray(),...camera.position.clone().sub(ctrl.target).toArray(),Math.min(W-state.left-state.right,(H-state.top-state.bottom)*1.65)/camera.zoom]
    },260)
  }
  function interrupt(){anim=undefined;manual=true;remember()}
  function clampView(){
    if(!state||!manual)return
    const t=ctrl.target,old=t.clone()
    t.clamp(vec(-810,-6,-830),vec(1230,55,790))
    camera.position.add(t.clone().sub(old))
    remember();invalidate()
  }
  ctrl.addEventListener('change',clampView)
  ctrl.addEventListener('start',interrupt)
  let pointDown: {x:number;y:number}|null=null
  function pick(e:PointerEvent|MouseEvent){
    const box=canvas.getBoundingClientRect()
    ray.setFromCamera(new T.Vector2((e.clientX-box.left)*2/box.width-1,1-(e.clientY-box.top)*2/box.height),camera)
    const hit=ray.intersectObjects(surfaces,false)[0]
    return hit?named.get(hit.object.userData.place):undefined
  }
  canvas.onpointerdown=e=>{
    if(!state.full)ctrl.enableZoom=true
    interrupt();moving=false;pointDown=e.button===0&&e.isPrimary?{x:e.clientX,y:e.clientY}:null
  }
  canvas.onpointercancel=()=>{pointDown=null}
  canvas.onpointermove=e=>{
    if(pointDown&&Math.hypot(pointDown.x-e.clientX,pointDown.y-e.clientY)>5)moving=true
    if(e.buttons||performance.now()-hoverAt<85||anim)return
    hoverAt=performance.now()
    const name=pick(e)?.name||''
    if(hover!==name){hover=name;canvas.style.cursor=hover?'pointer':'grab';paint()}
  }
  canvas.onpointerleave=()=>{if(!state.full)ctrl.enableZoom=false;hover='';paint()}
  canvas.onpointerup=e=>{
    if(pointDown&&!moving&&e.isPrimary&&activeFile===requested)events.select(pick(e))
    pointDown=null
  }
  canvas.ondblclick=e=>{const p=pick(e);if(p&&!moving)events.select(p,true)}
  const lost=(e:Event)=>{e.preventDefault();events.status('三维图形连接已中断')}
  canvas.addEventListener('webglcontextlost',lost)
  function zoomBy(f:number){
    interrupt()
    camera.zoom=T.MathUtils.clamp(camera.zoom*f,ctrl.minZoom,ctrl.maxZoom)
    projection();ctrl.update();invalidate();remember()
  }
  function turn(x:number,y:number,north=false){
    interrupt()
    const sphere=new T.Spherical().setFromVector3(camera.position.clone().sub(ctrl.target))
    sphere.theta=north?(state.zone==='X'?-34:90)*Math.PI/180:sphere.theta+x
    sphere.phi+=y
    camera.position.setFromSpherical(sphere).add(ctrl.target);ctrl.update();invalidate()
  }
  function update(next:Frame,force=false){
    const prev=state
    state=next
    const full=next.full, zone=next.zone
    const file=full||zone==='AB'?(zone==='X'?'xinghu':'honghe'):zone==='X'?'xhl':zone==='B'?'hhb':state.target?.name==='知津楼'?'zhijin':'hha'
    ctrl.enableZoom=full
    canvas.style.touchAction=full?'none':'pan-y'
    const changed=force||!prev||prev.zone!==zone||prev.target!==next.target||prev.second!==next.second||prev.mode!==next.mode||prev.full!==full
    const cross=prev&&(prev.zone==='X')!==(zone==='X')
    const fit=()=>{if(changed||!manual)frameTo(shot(state),!prev||cross);else invalidate()}
    if(file===requested&&!force){
      if(activeFile===file){if(prev.zone!==zone)filter();else paint();fit()}
      return
    }
    requested=file;abort?.abort()
    if(activeFile===file){events.status('');filter();fit();return}
    const task=abort=new AbortController()
    events.status('loading')
    if(prev&&!cross&&prev.zone===zone)fit()
    void (async()=>{
      const res=await fetch('/assets/campus/'+file+'.glb.gz?v=survey-20261218-1',{signal:task.signal})
      if(!res.ok||!res.body)throw Error()
      const raw=await res.arrayBuffer()
      const bytes=new Uint8Array(raw)[0]===31
        ?await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer()
        :raw
      if(task.signal.aborted)return
      const {scene:model}=await new GLTFLoader().parseAsync(bytes,'')
      if(task.signal.aborted||disposed){release(model);return}
      model.traverse(o=>{
        if(o instanceof T.Mesh){
          o.material=o.material.clone()
          o.material.flatShading=true
          o.castShadow=o.receiveShadow=true
          o.geometry.computeBoundingBox()
        }
      })
      if(sceneModel){scene.remove(sceneModel);release(sceneModel)}
      sceneModel=model;activeFile=file;scene.add(model)
      filter();frameTo(shot(state),!prev||cross||prev.zone!==state.zone)
      events.status('');invalidate()
    })().catch(()=>{if(!task.signal.aborted&&!disposed){events.status('三维模型暂时无法加载')}})
  }
  const observer=new ResizeObserver(()=>{
    if(!state)return
    measure()
    if(!manual)frameTo(shot(state),true)
    else {projection();invalidate()}
  })
  observer.observe(host)
  return {update,zoomBy,turn,reset:()=>frameTo(shot(state)),dispose(){
    disposed=true;abort?.abort();observer.disconnect()
    cancelAnimationFrame(running);clearTimeout(rememberTimer)
    ctrl.dispose();sun.shadow.dispose();release(scene)
    canvas.removeEventListener('webglcontextlost',lost);r.dispose();r.forceContextLoss();canvas.remove()
    anchors.forEach(el=>el.remove())
  }}
}
