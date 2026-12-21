import type {Directive} from 'vue'

// The browser composites the current backdrop (including WebGL). Only the edge normals
// are static. Rebuild the displacement texture on resize, never on camera movement.
let seq=0
const clean=new WeakMap<HTMLElement,()=>void>()
const ns='http://www.w3.org/2000/svg'
export const vLens:Directive<HTMLElement>={
  mounted(el){
    el.classList.add('lens')
    if(!window.ResizeObserver || !window.CSS?.supports('backdrop-filter','url(#lens)')) return
    const svg=document.createElementNS(ns,'svg'),id='rim-'+ ++seq
    svg.setAttribute('width','0');svg.setAttribute('height','0')
    svg.style.position='absolute'
    svg.setAttribute('aria-hidden','true')
    svg.innerHTML='<filter id="'+id+'" color-interpolation-filters="sRGB" x="0%" y="0%" width="100%" height="100%"><feImage preserveAspectRatio="none" width="100%" height="100%" result="edges"/><feDisplacementMap in="SourceGraphic" in2="edges" scale="14" xChannelSelector="R" yChannelSelector="G"/></filter>'
    document.body.append(svg)
    function rebuild(){
      const w=el.offsetWidth,h=el.offsetHeight
      if(!w||!h||w*h>500000)return
      const canvas=document.createElement('canvas')
      canvas.width=w;canvas.height=h
      const ctx=canvas.getContext('2d')
      if(!ctx)return
      const r=Math.min(w/2,h/2,parseFloat(getComputedStyle(el).borderTopLeftRadius)||24)
      const img=ctx.createImageData(w,h)
      for(let y=0,j=0;y<h;y++)for(let x=0;x<w;x++,j+=4){
        const dx=x-Math.max(r,Math.min(x,w-r)),dy=y-Math.max(r,Math.min(y,h-r))
        const d=Math.hypot(dx,dy),k=Math.max(0,1-(r-d)/9)
        const bend=-115*Math.sin(Math.min(1,k)*1.55)/(d||1)
        img.data[j]=128+dx*bend;img.data[j+1]=128+dy*bend;img.data[j+3]=255
      }
      ctx.putImageData(img,0,0)
      svg.querySelector('feImage')!.setAttribute('href',canvas.toDataURL())
      el.style.setProperty('--rim','url(#'+id+')')
    }
    function move(e:PointerEvent){
      const rect=el.getBoundingClientRect()
      el.style.setProperty('--shine-x',e.clientX-rect.left+'px')
      el.style.setProperty('--shine-y',e.clientY-rect.top+'px')
    }
    el.addEventListener('pointermove',move)
    const ro=new ResizeObserver(rebuild)
    ro.observe(el)
    clean.set(el,()=>{ro.disconnect();svg.remove();el.removeEventListener('pointermove',move)})
  },
  unmounted(el){clean.get(el)?.();clean.delete(el)}
}
