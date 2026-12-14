(function notes(){
"use strict";
const get=id=>document.getElementById(id);
const editor=get("note-text"), status=get("note-status"), preview=get("note-preview");
const sessions=new Map();
let current=null, viewing=false, previewRequest=0;
const legacyPrefix="ika-research-note-v1:";
const localPage=location.protocol==="http:" && ["127.0.0.1","localhost"].includes(location.hostname);
let notesOrigin=location.origin, connection;
const api=(code,path)=>`${notesOrigin}/ika-notes/${code}/${path}`;
function connect(code){
  if(!localPage)throw Error("请在本机 ika 页面编辑项目笔记");
  if(location.port!=="8086")return;
  connection??=(async()=>{
    const check=await fetch(api(code,"note"),{cache:"no-store"});
    // 旧主站尚未加载笔记路由时，连接本机的笔记服务。
    if(check.status===404 && !check.headers.get("Content-Type")?.includes("application/json")){
      notesOrigin=`http://${location.hostname}:18086`;
    }
  })().catch(error=>{connection=undefined;throw error;});
  return connection;
}
async function request(code,path,body){
  const options=body===undefined?{}:body instanceof Blob?{method:"POST",body}:{
    method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
  };
  await connect(code);
  let response;
  try{response=await fetch(api(code,path),{...options,cache:"no-store"});}
  catch{throw Error("无法连接项目笔记服务，请重试");}
  const data=await response.json().catch(()=>({}));
  if(!response.ok){
    const error=new Error(data.error||"无法连接笔记服务，请重新打开本机 ika 页面");
    error.status=response.status;
    throw error;
  }
  return data;
}
// 旧笔记只有原浏览器能读取。项目确认写入后再删除该键。
const imports=new Map();
function importOld(code){
  if(imports.has(code))return imports.get(code);
  const task=(async()=>{
    let old;
    try{old=localStorage.getItem(legacyPrefix+code);}catch{return;}
    if(old===null)return;
    const result=await request(code,"import",{text:old});
    if(localStorage.getItem(legacyPrefix+code)===old)localStorage.removeItem(legacyPrefix+code);
    if(result.file!=="研究笔记.md")return "旧稿已另存于该股票目录。";
  })().finally(()=>imports.delete(code));
  imports.set(code,task);
  return task;
}
async function migrateAll(){
  if(!localPage)return;
  let codes, failed=0, archived=0;
  try{codes=Object.keys(localStorage).filter(k=>/^ika-research-note-v1:[0-9]{6}$/.test(k)).map(k=>k.slice(legacyPrefix.length));}catch{return;}
  for(const code of codes){
    try{if(await importOld(code))archived++;}
    catch{failed++;}
  }
  const notices=[];
  if(archived)notices.push(`${archived} 只股票的旧稿已另存于项目目录。`);
  if(failed)notices.push(`${failed} 只股票的旧笔记待迁移，重新打开此页可重试。`);
  get("note-migration").textContent=notices.join(" ");
}
function toolsEnabled(s){
  const ready=Boolean(s?.loaded);
  editor.disabled=!ready||viewing;
  get("note-actions").disabled=!ready;
  get("note-format").hidden=viewing;
  get("note-mode").textContent=viewing?"返回编辑":"预览";
  editor.hidden=viewing;
  preview.hidden=!viewing;
  get("note-recover").hidden=!s?.conflict;
  get("note-retry").hidden=!s?.error || Boolean(s.conflict);
}
function message(s,text){
  s.message=text;
  if(s===current){status.textContent=text;toolsEnabled(s);}
}
async function save(s){
  clearTimeout(s.timer);
  if(!s.loaded||s.conflict||s.busy||s.text===s.saved)return;
  s.busy=true;s.error=false;
  try{
    while(s.text!==s.saved){
      const text=s.text;
      const result=await request(s.code,"note",{text,revision:s.revision});
      s.saved=text;s.revision=result.revision;
    }
    message(s,"已保存到项目 · "+fileName(s));
  }catch(error){
    s.error=true;s.conflict=error.status===409;
    message(s,s.conflict?"磁盘版本已有改动，当前草稿可另存后重新载入。":`保存失败 · ${error.message}`);
  }finally{s.busy=false;}
}
function fileName(s){return `研究笔记/${s.code}/研究笔记.md`;}
function changed(s,text){
  s.text=text;
  if(!s.conflict){
    clearTimeout(s.timer);
    if(s.text===s.saved && !s.busy){
      s.error=false;
      message(s,fileName(s));
      return;
    }
    message(s,"正在保存到项目…");
    s.timer=setTimeout(()=>save(s),350);
  }
}
async function load(s){
  s.loading=true;s.error=false;
  try{
    const notice=await importOld(s.code);
    const data=await request(s.code,"note");
    s.saved=data.text;s.text=data.text;s.revision=data.revision;s.loaded=true;
    message(s,(notice||"")+fileName(s));
  }catch(error){s.error=true;message(s,"读取失败 · "+error.message);}
  finally{
    s.loading=false;
    if(current===s){editor.value=s.text;toolsEnabled(s);}
  }
}
function select(stock){
  const previous=current;
  if(previous)save(previous);
  viewing=false;previewRequest++;
  get("note-stock").textContent=stock?`${stock.name} · ${stock.code}`:"";
  if(!stock){current=null;editor.value="";status.textContent="请先添加股票。";toolsEnabled(null);return;}
  let s=sessions.get(stock.code);
  if(!s){
    s={code:stock.code,text:"",saved:"",revision:null,loaded:false,busy:false,loading:false,uploads:0,message:"正在读取项目笔记…"};
    sessions.set(s.code,s);
  }
  current=s;
  editor.value=s.text;status.textContent=s.message;
  // 切回已落盘的笔记时也读回项目文件，支持外部 Markdown 编辑器。
  if(previous!==s&&!s.loading&&!s.busy&&!s.uploads&&s.text===s.saved){s.loaded=false;load(s);}
  toolsEnabled(s);
}
editor.addEventListener("input",()=>{if(current?.loaded)changed(current,editor.value);});
editor.addEventListener("blur",()=>{if(current)save(current);});
function insert(prefix,suffix="",sample="文字"){
  const start=editor.selectionStart,end=editor.selectionEnd;
  const text=editor.value.slice(start,end)||sample;
  editor.setRangeText(prefix+text+suffix,start,end,"end");
  editor.focus();editor.setSelectionRange(start+prefix.length,start+prefix.length+text.length);
  changed(current,editor.value);
}
get("note-format").addEventListener("click",e=>{
  const type=e.target.closest("[data-style]")?.dataset.style;
  if(!type||!current?.loaded)return;
  const wrap={bold:["**","**"],italic:["*","*"],heading:["## ","","标题"],list:["- ","","事项"],quote:["> ","","引用"]}[type];
  if(wrap)insert(...wrap);
});
async function switchView(){
  const s=current;if(!s?.loaded)return;
  viewing=!viewing;toolsEnabled(s);const token=++previewRequest;
  if(!viewing){editor.focus();return;}
  preview.textContent="正在生成预览…";
  try{
    const result=await request(s.code,"preview",{text:s.text});
    if(token!==previewRequest||s!==current)return;
    const doc=document.createElement("template");doc.innerHTML=result.html;
    for(const image of doc.content.querySelectorAll("img")){
      const src=image.getAttribute("src")||"";
      if(/^images\/[a-f0-9]{64}\.(png|jpg|gif|webp)$/.test(src))image.src=api(s.code,src);
      else if(!/^https?:\/\//i.test(src))image.removeAttribute("src");
    }
    for(const a of doc.content.querySelectorAll("a")){a.target="_blank";a.rel="noopener noreferrer";}
    preview.replaceChildren(doc.content);
    if(!s.text.trim())preview.textContent="暂无笔记。";
  }catch(error){if(s===current&&token===previewRequest)preview.textContent=error.message;}
}
get("note-mode").addEventListener("click",switchView);
get("note-save").addEventListener("click",()=>{if(current)save(current);});
get("note-retry").addEventListener("click",()=>{if(current?.loaded)save(current);else if(current&&!current.loading)load(current);});
get("note-recover").addEventListener("click",async()=>{
  const s=current;if(!s?.conflict)return;
  try{
    const text=s.text;
    const result=await request(s.code,"backup",{text});
    if(text!==s.text)return;
    s.conflict=false;s.loaded=false;
    if(s===current)toolsEnabled(s);
    await load(s);
    if(s.loaded)message(s,"草稿已保存为 "+result.file+"，已重新载入项目笔记。");
  }catch(error){message(s,error.message);}
});
async function upload(files){
  const s=current;if(!s?.loaded||!files.length)return;
  const original=editor.value, cursor=editor.selectionEnd, links=[];
  s.uploads++;
  let failure="";
  try{
    for(const file of files){
      if(file.size>12*1024*1024)throw Error("单张图片上限为 12 MiB");
      const result=await request(s.code,"images",file);
      links.push(`![图片](${result.path})`);
    }
  }catch(error){failure=error.message;}
  finally{
    if(links.length){
      const pos=s.text===original?cursor:s.text.length;
      const snippet="\n"+links.join("\n")+"\n";
      changed(s,s.text.slice(0,pos)+snippet+s.text.slice(pos));
      if(s===current){
        editor.value=s.text;editor.setSelectionRange(pos+snippet.length,pos+snippet.length);
        if(viewing){viewing=false;switchView();}
      }
      await save(s);
    }
    s.uploads--;
    if(failure&&s===current)get("note-upload-status").textContent="图片上传失败 · "+failure;
  }
}
get("note-file-button").addEventListener("click",()=>get("note-files").click());
get("note-files").addEventListener("change",e=>{
  const files=Array.from(e.target.files);e.target.value="";get("note-upload-status").textContent="";upload(files);
});
editor.addEventListener("paste",e=>{
  const files=Array.from(e.clipboardData?.files||[]).filter(f=>f.type.startsWith("image/"));
  if(files.length){e.preventDefault();get("note-upload-status").textContent="";upload(files);}
});
window.addEventListener("beforeunload",e=>{
  if([...sessions.values()].some(s=>s.uploads||s.busy||s.text!==s.saved)){e.preventDefault();e.returnValue="";}
});
document.addEventListener("visibilitychange",()=>{if(document.hidden)for(const s of sessions.values())save(s);});
window.ikaNotes={select};
migrateAll();
})();
