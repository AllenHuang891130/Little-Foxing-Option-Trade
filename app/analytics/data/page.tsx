'use client';
import Link from 'next/link';
import {useRef,useState} from 'react';
import {UploadCloud, ArrowLeft, FolderCheck} from 'lucide-react';
import styles from './data.module.css';

const base=process.env.NEXT_PUBLIC_API_BASE_URL?.trim().replace(/\/$/,'')||'http://localhost:8000';
const kinds={day:'日盤',night:'夜盤',inst:'三大法人'};
const statuses={preview:'待確認',saved:'已上傳',exists:'已存在，保留原檔',failed:'寫入失敗'};
type Kind=keyof typeof kinds;
type Row={date:string;kind:Kind;count:number;status:keyof typeof statuses;estimate:boolean;name:string};
type Day={date:string}&Record<Kind,boolean>;
const columns=Object.keys(kinds) as Kind[];
function taipei(offset:number){
 const t=new Date(Date.now()+8*3600000-offset*86400000);
 return t.toISOString().slice(0,10);
}
export default function DataManagement(){
 const [files,setFiles]=useState<File[]>([]);
 const [password,setPassword]=useState('');
 const [token,setToken]=useState('');
 const [rows,setRows]=useState<Row[]>([]);
 const [days,setDays]=useState<Day[]>([]);
 const [from,setFrom]=useState(()=>taipei(29));
 const [to,setTo]=useState(()=>taipei(0));
 const [busy,setBusy]=useState(false);
 const [msg,setMsg]=useState('');
 const [notice,setNotice]=useState('');
 const [drag,setDrag]=useState(false);
 const input=useRef<HTMLInputElement>(null);
 function choose(list:FileList|null){
  if(!list||busy)return;
  const selected=Array.from(list);
  setToken('');setRows([]);setMsg('');
  if(selected.length>16||selected.reduce((n,f)=>n+f.size,0)>24*1024*1024){
   setFiles([]);setMsg('請分批選取，每批最多 16 個檔案、24 MB。');return;
  }
  setFiles(selected);
 }
 async function request(path:string,body?:FormData){
  const res=await fetch(base+path,{method:body?'POST':'GET',headers:{'X-Research-Password':password},body,cache:'no-store'});
  const value=await res.json().catch(()=>({}));
  if(!res.ok)throw Error(res.status===401?'管理密碼不正確。':typeof value.detail==='string'?value.detail:'請求失敗，請確認後端已更新。');
  return value;
 }
 async function refresh(start=from,end=to){
  setBusy(true);setNotice('正在讀取雲端清單…');setDays([]);
  try{
   const data=await request('/data/inventory?start='+start+'&end='+end);
   setDays(data.rows);setNotice('已讀取 '+data.rows.length+' 個日曆日。');
  }catch(e){setNotice(String(e))}
  finally{setBusy(false)}
 }
 async function submit(){
  setBusy(true);setMsg(token?'正在寫入 Supabase…':'正在辨識檔案及計算 IV，請稍候…');
  const body=new FormData();
  files.forEach(file=>body.append('files',file));
  if(token)body.append('token',token);
  try{
   const data=await request('/data/import',body);
   const results:Row[]=data.rows;
   setRows(results);
   if(!token){
    setToken(data.token);setMsg('請核對交易日期和盤別。尚未寫入雲端。');
   }else{
    setToken('');
    const count=(key:string)=>results.filter(r=>r.status===key).length;
    setMsg('新增 '+count('saved')+' 份，略過 '+count('exists')+' 份，失敗 '+count('failed')+' 份。');
    const start=results[0].date,end=results[results.length-1].date;
    setFrom(start);setTo(end);await refresh(start,end);
   }
  }catch(e){setToken('');setRows([]);setMsg(String(e)+' 請查詢雲端清單確認目前狀態。')}
  finally{setBusy(false)}
 }
 return <div className={styles.page}>
  <Link href="/analytics/options"><ArrowLeft size={15}/> 返回選擇權分析</Link>
  <div className="eyebrow">LITTLE FOXING / MARKET DATA</div>
  <h1 className="pagetitle">資料管理</h1>
  <p>將期交所原始報表轉成分析快取。日期取自檔案內容，不需改檔名。</p>
  <section className="panel">
   <label>管理密碼（沿用 Research Library）<input type="password" disabled={busy} autoComplete="off" value={password} onChange={e=>{setPassword(e.target.value);setToken('');setRows([]);setDays([]);setNotice('');setMsg('')}}/></label>
   <h2>01　匯入交易資料</h2>
   <p>行情請一起選取同日 TXO 選擇權與 MTX 小台期貨。三大法人買賣權分計可單獨匯入。</p>
   <input ref={input} type="file" multiple hidden accept=".csv,.json,.zip" onChange={e=>{choose(e.target.files);e.target.value=''}}/>
   <button className={styles.drop} data-active={drag} disabled={busy} onClick={()=>input.current?.click()}
    onDragOver={e=>{e.preventDefault();setDrag(true)}} onDragLeave={()=>setDrag(false)}
    onDrop={e=>{e.preventDefault();setDrag(false);choose(e.dataTransfer.files)}}>
    <UploadCloud size={28}/><strong>拖曳檔案到這裡，或點選檔案</strong>
    <span>CSV、JSON 或含以上報表的 ZIP · 每批 24 MB 以內</span>
   </button>
   <p>目前不含 MTX 逐筆成交 ZIP。已有同名快取時會保留原檔。</p>
   {files.length>0&&<ul>{files.map((f,i)=><li key={i}>{f.name} · {Math.ceil(f.size/1024)} KB</li>)}</ul>}
   {rows.length>0&&<div className={styles.scroll}><table><thead><tr><th>交易日</th><th>資料</th><th>筆數</th><th>狀態</th></tr></thead>
    <tbody>{rows.map(r=><tr key={r.name}><td>{r.date}</td><td>{kinds[r.kind]}</td><td>{r.count}</td><td>{statuses[r.status]}</td></tr>)}</tbody></table></div>}
   {rows.some(r=>r.estimate)&&<p>部分契約缺少到期日，已沿用 V4 推估，遇假日請核對。</p>}
   <p role="status">{msg}</p>
   <button className={styles.action} disabled={busy||!password||!files.length} onClick={submit}>{token?'確認上傳至 Supabase':'辨識並預覽'}</button>
  </section>
  <section className="panel">
   <h2><FolderCheck size={21}/> 雲端資料清單</h2>
   <p>查詢最多 366 個日曆日。勾選代表檔案存在，未驗證內容。缺檔可能是休市。日夜盤比較需核對兩個歸屬日，法人分析需多日資料。</p>
   <div className={styles.range}>
    <label>開始日期<input disabled={busy} type="date" value={from} onChange={e=>{setDays([]);setNotice('');setFrom(e.target.value)}}/></label>
    <label>結束日期<input disabled={busy} type="date" value={to} onChange={e=>{setDays([]);setNotice('');setTo(e.target.value)}}/></label>
    <button className={styles.action} disabled={busy||!password||!from||!to||from>to} onClick={()=>refresh()}>查詢清單</button>
   </div>
   <p role="status">{notice}</p>
   {days.length>0&&<div className={styles.scroll}><table><thead><tr><th>交易歸屬日</th>{columns.map(k=><th key={k}>{kinds[k]}</th>)}<th>單日分析</th></tr></thead>
   <tbody>{days.map(d=><tr key={d.date}><td>{d.date}</td>{columns.map(k=><td key={k} data-ok={d[k]}>{d[k]?'✓ 有檔':'缺檔'}</td>)}<td>{d.day?'可嘗試分析':'缺日盤'}</td></tr>)}</tbody></table></div>}
  </section>
 </div>
}
