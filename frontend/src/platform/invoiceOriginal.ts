import { invoiceFile } from './api'

export async function uploadInvoiceOriginal(path:string,file:File) {
  await invoiceFile(path,file)
}

export async function openInvoiceOriginal(path:string) {
  const viewer=window.open('about:blank','_blank')
  if(!viewer) throw new Error('请允许工作台打开打印窗口。')
  viewer.opener=null
  const doc=viewer.document
  doc.title='发票原件'
  doc.body.textContent='正在读取原件…'
  try {
    const response=await invoiceFile(path)
    const blob=await response.blob()
    if(!['application/pdf','image/jpeg','image/png'].includes(blob.type)) throw new Error('原件格式无法打印。')
    if(viewer.closed) return
    const url=URL.createObjectURL(blob)
    if(blob.type==='application/pdf') {
      viewer.location.replace(url)
      const timer=window.setInterval(()=>{ if(viewer.closed) {URL.revokeObjectURL(url);window.clearInterval(timer)} },1000)
      return
    }
    const style=doc.createElement('style')
    style.textContent='body{margin:16px;font:16px sans-serif}button{padding:8px 16px}img{display:block;max-width:100%;margin:12px auto}@media print{button{display:none}body,img{margin:0}}'
    const print=doc.createElement('button')
    print.textContent='打印原件'
    print.disabled=true
    print.onclick=()=>viewer.print()
    const img=doc.createElement('img')
    img.alt='发票原件'
    img.onload=()=>{print.disabled=false}
    img.src=url
    doc.head.append(style)
    doc.body.replaceChildren(print,img)
    viewer.addEventListener('pagehide',()=>URL.revokeObjectURL(url),{once:true})
  } catch(error) {
    viewer.close()
    throw error
  }
}
