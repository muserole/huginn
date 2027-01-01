'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const token = document.querySelector('meta[name="webgrab-token"]').content;
const symbols = {
  library:'M4 4h4v16H4zM11 4v16M14 5l4-1 4 15-4 1z',
  failures:'M4 4h11l5 5v11H4zM15 4v5h5M9 13h6M9 16h3',
  sources:'M3 4h18v6H3zM3 14h18v6H3zM7 7h1M7 17h1',
  feed:'M4 4h16v16H4zM8 8h8M8 12h8M8 16h4',
  verify:'M12 3 4 6v6c0 4 3.5 7 8 9 4.5-2 8-5 8-9V6L12 3ZM8.5 12l2.5 2.5 5-5',
  logs:'M3 4v6h6M4 9a9 9 0 1 1 1 9M12 7v5l3 2', search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0ZM15 15l6 6',
  refresh:'M3 4v6h6M21 20v-6h-6M4 9a8 8 0 0 1 15-1M20 15a8 8 0 0 1-15 1',
  plus:'M12 4v16M4 12h16', play:'M6 4v16l13-8Z', pause:'M8 5v14M16 5v14',
  upload:'M12 16V3M7 8l5-5 5 5M4 15v6h16v-6', download:'M12 3v13m-5-5 5 5 5-5M4 15v6h16v-6',
  next:'m9 5 7 7-7 7', prev:'m15 5-7 7 7 7', down:'m6 9 6 6 6-6',
  close:'m6 6 12 12M6 18 18 6', ok:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM8 12l3 3 5-6',
  wait:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM9.5 9v6M14.5 9v6',
  warn:'m12 3 10 17H2L12 3ZM12 10v4M12 17v.2',
  test:'M6 4h12v16H6zM10 9v6l5-3z', more:'M5 12h.2M12 12h.2M19 12h.2',
  trash:'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7',
  edit:'M4 16v4h4L21 7l-4-4L4 16ZM14 6l4 4'
};
function icon(id) {
  return `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="${id==='more'?3:1.8}"><path d="${symbols[id]}"/></svg>`;
}
const unattendedHint='后台服务无法显示验证窗口。请暂停监测，等当前检查结束，再停止后台任务。用同一账户在桌面前台运行管理平台，亲自完成验证。';
const views = {sources:'信源管理',library:'资料库',feed:'内容动态',failures:'补查清单',verify:'人工验证',logs:'运行记录'};
const topics = ['宏观经济','金融','可持续金融','人工智能'];
const states = {auth:'认证失败',ok:'正常',pending:'待检查',limited:'限流',robots:'站点限制',network:'网络异常',timeout:'超时',
  disabled:'已停用',blocked:'已暂停',verification:'待验证',missing:'页面失效',browser:'浏览器异常',
  layout:'提取异常',error:'异常',active:'抓取中',queued:'排队中',site_wait:'同站等待',partial:'部分读取'};
const phases = {running:'抓取中',queued:'排队中',site_wait:'同站等待',backoff:'延后重试',
  scheduled:'按计划检查',verification:'待验证',blocked:'访问暂停',paused:'定时暂停',disabled:'已停用'};
const methods = {static:'静态网页',browser:'浏览器渲染',json:'JSON 接口',session:'专用浏览器',
  rss:'RSS 订阅',imap:'IMAP 邮箱',demo:'离线样本',unknown:'方式未知'};
const kinds = {added:'新增条目',changed:'正文变更',retitled:'标题更新',recovered:'已恢复',verification:'待验证',unavailable:'读取异常'};
const groups = [['','全部信源','sources','blue'],['ok','读取正常','ok','green'],['attention','需要处理','warn','amber'],['disabled','已停用','wait','gray']];
const resultState = row => row.phase==='site_wait'?'site_wait':row.partial&&row.status==='ok'?'partial':row.status;
const status = row => row.phase==='running'||row.active?'active':row.phase==='queued'||row.queued?'queued':resultState(row);
const group = row => ['ok','disabled','pending','site_wait'].includes(resultState(row))?resultState(row):'attention';
const needsVerification = row => ['verification','blocked'].includes(resultState(row));
const tone = item => ['ok','added','recovered'].includes(item)?'green':['pending','disabled'].includes(item)?'gray':
  ['active','queued','site_wait','changed','verification','retitled'].includes(item)?'blue':'amber';
const when = (iso, short=false) => {
  if (!iso) return '—';
  const s = new Date(Date.parse(iso)+28800000).toISOString();
  return short ? s.slice(11,16) : s.slice(5,16).replace('T',' ');
};
function documentTime(value) {
  const raw=String(value||'').trim();
  if(!raw)return '未提供';
  // Only convert a clock time with an explicit offset. Dates often identify an issue.
  if(/\d{1,2}:\d{2}.*(?:Z|[+-]\d{2}:?\d{2}|GMT|UTC)$/i.test(raw)){
    const bj=new Date(Date.parse(raw)+28800000);
    if(Number.isFinite(bj.getTime()))return bj.toISOString().slice(0,19).replace('T',' ')+' 北京时间';
  }
  if(/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw))
    return raw.replace('T',' ')+'（时区未注明）';
  return raw;
}
function libraryTime(doc,sort) {
  const [label,value]=sort==='published'?['发布',doc.published]:
    sort==='collected'?['收录',doc.collected_at]:['更新',doc.updated_at];
  const stamp=documentTime(value);
  return `<div class="minor librarytime" title="${esc(stamp)}"><span>${label}</span>${esc(stamp.replace(' 北京时间',''))}</div>`;
}
const sourceId = id => id?`<p class="hint sourceid">信源 ID　<code>${esc(id)}</code></p>`:'';
const interval = m => m%1440===0?m/1440+' 天':m%60===0?m/60+' 小时':m+' 分钟';
const opts = (rows, chosen) => rows.map(([v,t]) => `<option value="${esc(v)}"${String(v)===String(chosen)?' selected':''}>${esc(t)}</option>`).join('');
const action = (id,text,cl='',idx='') => `<button type="button" data-act="${id}" data-idx="${idx}" class="${cl}">${text}</button>`;
const $dlg = $('dialog');
let data, view='sources', topic='', facet='', page=1, size=10, chosen=new Set(), visible=[], toastTimer, revision, submitting=false, refreshId=0;
const srcView = () => view==='sources'||view==='verify';
const topicTag = name => `<span class="topiclabel ${['blue','amber','green','purple'][topics.indexOf(name)]||'gray'}">${esc(name)}</span>`;
const label = (k,text) => `<span class="status ${tone(k)}"><i class="dot"></i>${esc(text)}</span>`;
function link(title, url) {
  if (!data.demo && /^https?:\/\//i.test(url)) return `<a target="_blank" rel="noopener noreferrer" href="${esc(url)}">${esc(title)}</a>`;
  return esc(title);
}
function samples(items) {
  return items?.length ? `<ol class="samples">${items.map(s=>`<li>${link(s.title,s.url)}${s.summary?`<p class="sampleSummary">${esc(s.summary)}</p>`:''}</li>`).join('')}</ol>` : '';
}
async function api(action, params={}) {
  let res;
  try {
    const endpoint=['preview_config','import_config'].includes(action)?'/api/config':'/api';
    res=await fetch(endpoint,{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json','X-WebGrab':token},body:JSON.stringify({action,...params})});
  } catch {throw new Error('无法连接本机服务，请检查管理程序是否仍在运行。');}
  const obj=await res.json();
  if(!res.ok) throw new Error(obj.error||'请求失败，请重试。');
  return obj;
}
function toast(msg) {
  clearTimeout(toastTimer); $('toast').textContent=msg; $('toast').hidden=false;
  toastTimer=setTimeout(()=>$('toast').hidden=true,4000);
}
function error(msg) {
  if($dlg.open && $('err')) { $('err').textContent=msg; $('err').hidden=false; }
  else toast(msg);
}
async function refresh(manual=false) {
  const id=++refreshId;
  try {
    const result=await api('state');
    if(id!==refreshId||$dlg.open) return;
    $('server').textContent='本机服务已连接';$('server').parentElement.classList.remove('offline');
    if(data && result.version!==data.version) chosen.clear();
    const changed=!data||JSON.stringify({...data,generated_at:null})!==JSON.stringify({...result,generated_at:null});
    data=result;
    $('updated').textContent='北京时间 '+when(data.generated_at)+' 更新';
    if(changed||manual||$('banner').dataset.offline) render();
    delete $('banner').dataset.offline;
    if(manual) toast('已更新监测状态');
  } catch(e) {
    $('server').textContent='本机服务已断开';$('server').parentElement.classList.add('offline');
    $('banner').dataset.offline='1';$('banner').textContent=e.message;$('banner').hidden=false;
  }
}
async function change(op,params,msg) {
  if(submitting) return;
  submitting=true;refreshId++;
  try {
    data=await api(op,{...params,version:$dlg.open?revision:data.version});
    if($dlg.open) $dlg.close();
    chosen.clear();
    if(op==='import_config')reset();else render();
    toast(msg);
  } catch(e) {error(e.message);}
  finally{submitting=false;}
}
function drawScheduler() {
  const bar=$('scheduler'), s=data.scheduler;
  bar.hidden=view!=='sources'||!s;
  if(bar.hidden)return;
  const filter=$('phase');
  filter.innerHTML=opts([['','全部调度'],...Object.entries(phases)],filter.value);
  const metrics=[
    ['running','并发',Number(s.active)+' / '+Number(s.workers),'正在抓取的信源数 / 最大并发数'],
    ['queued','排队',s.phases.queued,'已到检查时间，等待开始'],
    ['site_wait','同站等待',s.phases.site_wait,'同站访问受限，本次尚未发起请求'],
    ['backoff','延后重试',s.phases.backoff,'上次检查未成功，按退避计划重试']
  ];
  $('workload').innerHTML=metrics.map(([key,name,n,hint])=>
    `<button type="button" data-phase="${key}" aria-pressed="${filter.value===key}" title="${hint}">${name}<b>${esc(n??0)}</b></button>`).join('');
}
function render() {
  const list=data.sources, verify=list.filter(s=>s.kind==='web'&&!s.json_provider&&(s.session||needsVerification(s)));
  const events=data.events.filter(e=>['added','changed','retitled'].includes(e.kind));
  const counts={library:Object.values(data.library_counts).reduce((n,v)=>n+v,0),failures:data.failures.length,sources:list.length,feed:events.length,verify:verify.filter(needsVerification).length,logs:data.events.length-events.length};
  $('nav').innerHTML=Object.entries(views).map(([id,v])=>`<button data-view="${id}" aria-current="${id===view}">${icon(id)}${v}<b class="${id==='verify'&&counts.verify?'pending':''}">${counts[id]}</b></button>`).join('');
  $('title').textContent=views[view]; document.title=views[view]+' · Huginn';
  $('crumb').innerHTML='工作台'+icon('next')+`<b>${views[view]}</b>`;
  $('demo').hidden=!data.demo;
  $('schedule').innerHTML=data.running?icon('pause')+'暂停监测':icon('play')+'开始监测';
  $('service').innerHTML=`<i class="dot"></i>${data.running?'定时监测中':'定时已暂停'}`;
  $('service').className=data.running?'on':'';
  const h=data.health;
  const overview=h&&view==='logs'&&data.running?
    `已启用 ${h.enabled} 个信源。上次检查成功 ${h.ok} · 部分读取 ${h.partial} · 失败或待验证 ${h.failed} · 同站等待 ${h.waiting} · 未检查 ${h.pending}。其中逾期至少 5 分钟的有 ${h.overdue} 个。`:'';
  const message=data.issue || overview || (view==='verify'?(data.unattended?unattendedHint:data.demo?'演示模式不打开验证窗口。':'在监测电脑的专用浏览器中完成验证。等待期间其他站点继续检查，10 分钟超时。'):
    !data.running?'定时检查已暂停。仍可编辑信源和测试抓取，开始监测后将按各信源的频率检查。':'');
  $('banner').textContent=message;$('banner').hidden=!message;
  const exchangeLabel={sources:'导入 OPML',failures:'下载清单',library:'AI 接入'}[view];
  $('exchange').hidden=!exchangeLabel;
  $('exchange').textContent=exchangeLabel||'';
  $('importConfig').hidden=$('exportConfig').hidden=view!=='sources';
  const extraView=['library','failures'].includes(view);
  $('channel').hidden=!extraView&&view!=='sources';
  $('sort').hidden=view!=='library';
  drawScheduler();
  for(const k of ['period','status','org']) $(k).hidden=extraView;
  if(extraView) {drawCollection();return;}
  const groupRows=srcView()?(view==='sources'?list:verify):view==='feed'?events:data.events.filter(e=>!['added','changed','retitled'].includes(e.kind));
  const cats=['',...new Set([...topics,...groupRows.map(r=>r.category)])];
  if(!cats.includes(topic)) topic='';
  $('topics').innerHTML=cats.map(t=>`<button data-topic="${esc(t)}" aria-current="${topic===t}"><i></i><span>${esc(t||'全部领域')}</span><b>${t?groupRows.filter(x=>x.category===t).length:groupRows.length}</b></button>`).join('');
  function select(id,options) {const el=$(id);const prev=el.value;el.innerHTML=opts(options,prev);}
  select('channel',[['','全部渠道'],['web','网页'],['json','JSON 接口'],['rss','RSS'],['mail','邮箱']]);
  const unique=(arr)=>[...new Set(arr)].sort((a,b)=>a.localeCompare(b,'zh'));
  select('org',[['','全部机构'],...unique(groupRows.map(r=>r.institution)).map(i=>[i,i])]);
  select('period',srcView()?[['','全部频率'],...[...new Set(groupRows.map(r=>r.config.interval_minutes))].sort((a,b)=>a-b).map(m=>[m,interval(m)])]:
    [['','全部时间'],[1,'近 24 小时'],[7,'近 7 天'],[30,'近 30 天']]);
  const filters=srcView()?states:kinds;
  select('status',[['',srcView()?'全部状态':'全部类型'],...Object.entries(filters).filter(([key])=>groupRows.some(r=>(srcView()?status(r):r.kind)===key))]);
  $('search').placeholder=srcView()?'搜索编号、信源 ID、名称、机构或网址':'搜索标题、机构或内容';
  $('foot').textContent=(data.demo?'演示数据均为虚构，试抓仅使用内置样本。  ':'')+
    (srcView()?'点击信源名称查看样本与检查记录，点击频率修改间隔与时段。检查时间为北京时间。':'显示最近 1,000 条事件中的匹配结果，时间为北京时间。');
  drawList();
}
function drawList() {
  if(!data)return;
  if(['library','failures'].includes(view)){drawCollection();return;}
  const source=srcView(), list=data.sources;
  const terms=$('search').value.trim().toLowerCase().split(/\s+/);
  const org=$('org').value,period=Number($('period').value),st=$('status').value;
  let rows=(source?list:data.events).filter(r=>{
    if(view==='verify'&&(r.kind!=='web'||r.json_provider||(!r.session&&!needsVerification(r))))return false;
    if(view==='sources'&&$('phase').value&&$('phase').value!==r.phase)return false;
    if(view==='sources'&&$('channel').value&&$('channel').value!==(r.json_provider?'json':r.kind))return false;
    if(!source && (view==='feed')!==['added','retitled','changed'].includes(r.kind))return false;
    if((topic&&topic!==r.category)||(org&&org!==r.institution))return false;
    if(period&&(source?r.config.interval_minutes!==period:Date.parse(data.generated_at)-Date.parse(r.at)>period*86400000))return false;
    const text=[r.name,r.config?.source_id,r.url,r.source,r.title,r.institution,r.before,r.after,r.category,r.message].join(' ').toLowerCase();
    return terms.every(s=>text.includes(s));
  });
  if(view==='verify'){
    const rank={verification:0,blocked:1};
    rows.sort((a,b)=>(rank[a.status]??2)-(rank[b.status]??2));
  }
  $('stats').innerHTML=view==='sources'?groups.map(([id,name,symbol,t])=>
    `<button data-group="${id}" class="${t}" aria-pressed="${facet===id&&!st}"><i>${icon(symbol)}</i><span><small>${name}</small><strong>${id?rows.filter(r=>group(r)===id).length:rows.length}</strong></span></button>`).join(''):'';
  rows=rows.filter(r=>(!facet||group(r)===facet)&&(!st||(source?status(r):r.kind)===st));
  const pages=Math.max(1,Math.ceil(rows.length/size));
  page=Math.min(pages,Math.max(1,page));
  const start=(page-1)*size;
  visible=rows.slice(start,start+size);
  const head=`<div class="entry thead"><input type="checkbox" id="all" aria-label="选择本页"><div>信源名称</div><div>研究领域</div><div>监测频率</div><div>上次 / 下次检查</div><div>状态</div><div>操作</div></div>`;
  if(!rows.length) {
    $('list').innerHTML=`<div class="empty">${icon('search')}${!list.length&&source?'还没有信源，添加第一个监测栏目。':!source&&!data.events.length?'还没有记录，首次成功抓取会建立对照记录。':'暂无匹配结果'}${!list.length&&source?action('add','新增信源','primary'):action('clear','清除筛选')}</div>`;
  } else $('list').innerHTML=source?head+visible.map(r=>entry(r,list.indexOf(r))).join(''):visible.map(eventRow).join('');
  const numbers=Array.from({length:Math.min(pages,3)},(_,j)=>Math.max(1,Math.min(page-1,pages-2))+j);
  $('pager').innerHTML=`<span>共 ${rows.length} 条</span><select id="size" aria-label="每页条数">${opts([10,20,50,100].map(n=>[n,n+' 条 / 页']),size)}</select><div class="pagernav">
    <button aria-label="上一页" data-page="${page-1}" ${page===1?'disabled':''}>${icon('prev')}</button>
    ${numbers.map(n=>`<button data-page="${n}" class="${n===page?'current':''}">${n}</button>`).join('')}
    <button aria-label="下一页" data-page="${page+1}" ${page===pages?'disabled':''}>${icon('next')}</button></div>`;
  updateSelection();
}
function explanation(r) {
  if(r.phase==='site_wait') {
    const reason=({blocked:'同站访问已暂停',limited:'同站触发限流',robots:'同站访问规则受限'})[r.site_wait]||'同站访问受限';
    return reason+'，本次未向该信源发起请求。下方保留此前的检查记录。';
  }
  if(resultState(r)==='partial')return '部分资源或详情未读取。'+(r.message||'');
  return r.message;
}
function entry(r,i) {
  const short=/^[a-zA-Z]{2,}$/.test(r.institution)?r.institution.slice(0,3):Array.from(r.institution)[0];
  const avatar=['blue','amber','green','purple'][topics.indexOf(r.category)]||'gray';
  const domain=r.kind==='mail'?'邮箱 · '+r.config.host:
    (r.kind==='rss'?'RSS · ':r.json_provider?'JSON · ':r.config.fulltext?'全文 · ':r.config.track==='text'?'正文 · ':r.config.mode==='browser'?'动态 · ':'')+r.url.split('/')[2].replace(/^www\./,'');
  const sameDay=when(r.next_check).slice(0,5)===when(data.generated_at).slice(0,5);
  const next=r.phase==='site_wait'&&!r.next_check?'本次未请求':
    r.next_check?(Date.parse(r.next_check)<=Date.parse(data.generated_at)?'等待检查':(r.phase==='backoff'?'重试 ':'下次 ')+when(r.next_check,sameDay)):
    !r.enabled?'已停用':r.status==='verification'?'等待验证':!data.running||r.status==='blocked'?'已暂停':'等待检查';
  return `<div class="entry${chosen.has(r.name)?' selected':''}">
  <input type="checkbox" aria-label="选择 ${esc(r.name)}" data-select="${i}" ${chosen.has(r.name)?'checked':''}>
  <button class="identity" data-act="detail" data-idx="${i}" title="${esc(r.name)}"><span class="avatar ${avatar} ${short.length>1?'latin':''}">${esc(short)}</span>
    <span><b>${esc(r.name)}</b><small>${esc(domain)}</small>
    ${r.library_updated?`<small class="fresh" title="库内已知最新发布　${esc(documentTime(r.latest_published))}　库内更新　${esc(documentTime(r.library_updated))}">${r.latest_published?
      '已知最新发布　'+esc(documentTime(r.latest_published).slice(0,10)):'库内更新　'+esc(documentTime(r.library_updated).slice(0,10))}</small>`:''}</span></button>
  <div>${topicTag(r.category)}</div>
  ${action('freq',`<span>${interval(r.config.interval_minutes)}${r.config.monitor_windows?.length?`<small class="windowTag">${r.config.monitor_windows.length} 个时段</small>`:''}</span>`+icon('down'),'timebtn',i)}
  <div class="checktime" title="下次检查 ${esc(when(r.next_check))}">${when(r.last_checked)}<span class="sub">${next}</span></div>
  <div class="readstate" title="${esc(explanation(r))}">${label(status(r),states[status(r)]||'异常')}${r.phase==='backoff'?'<span class="sub">延后重试</span>':''}</div>
  <div class="rowops">${view==='verify'?action('verify','验证','link',i):action('test','试抓','link',i)}${action('edit','编辑','link edit',i)}
  <button class="kebab" aria-label="更多操作" data-act="menu" data-idx="${i}">${icon('more')}</button></div></div>`;
}
function eventRow(e) {
  const show=e.before!==undefined?`<details><summary>查看变更</summary><p>原文　${esc(e.before)}</p><p>现文　${esc(e.after)}</p></details>`:'';
  return `<article class="event">${label(e.kind,kinds[e.kind]||'记录')}<div><h3>${e.document_id?action('document',esc(e.title),'link',Number(e.document_id)):view==='feed'?link(e.title,e.url):esc(e.title)}</h3><span class="sub">${esc(e.source)}</span>${show}</div><div>${topicTag(e.category)}</div><div class="minor">${when(e.at)}</div></article>`;
}
function updateSelection() {
  const boxes=[...document.querySelectorAll('[data-select]')];
  boxes.forEach(b=>{b.checked=chosen.has(data.sources[b.dataset.select].name);b.parentElement.classList.toggle('selected',b.checked);});
  if($('all')) {
    const n=boxes.filter(b=>b.checked).length;
    $('all').checked=n===boxes.length;$('all').indeterminate=n>0&&n<boxes.length;
  }
  $('bulk').hidden=!chosen.size||!srcView();
  $('bulk').innerHTML=`已选择 ${chosen.size} 个${action('bulkfreq','调整频率')}${action('enable','启用')}${action('disable','停用')}${action('deselect','取消选择','plain')}`;
}
function modal(title,body,buttons='',drawer=false) {
  revision=data.version;
  $dlg.className=drawer?'drawer':'';
  $dlg.innerHTML=`<form id="editor">
    <div class="dlgh"><h2 id="dialogTitle">${esc(title)}</h2><button type="button" data-act="close" class="plain" aria-label="关闭">${icon('close')}</button></div>
    <div class="dlgmain" id="inside">${body}</div><div id="err" class="dialogerror" role="alert" hidden></div>
    ${buttons?'<div class="dlgf">'+buttons+'</div>':''}</form>`;
  $('editor').onsubmit=e=>e.preventDefault();
  if(!$dlg.open)$dlg.showModal();
}
const cancel=()=>action('close','取消');
const submit=(text,cl='primary')=>`<button type="submit" class="${cl}">${text}</button>`;
function confirmChange(title,body,button,cb,danger=false) {
  modal(title,`<p>${esc(body)}</p>`,cancel()+submit(button,danger?'danger':'primary'));
  $('editor').onsubmit=e=>{e.preventDefault();cb();};
}
const defaultZone='Asia/Shanghai';
function windowRow(value='-') {
  const [a,b]=value.split('-');
  const clock=(label,v,end)=>`<input type="text" required maxlength="5" aria-label="${label}" value="${esc(v)}"
    placeholder="${end?'11:00':'08:00'}" pattern="([01][0-9]|2[0-3]):[0-5][0-9]${end?'|24:00':''}" title="请用 24 小时制，如 09:30">`;
  return `<div class="windowRow">${clock('开始时间',a,false)}<span>至</span>${clock('结束时间',b,true)}
    <button type="button" class="plain" aria-label="移除时段">${icon('close')}</button></div>`;
}
function scheduleFields(cfg) {
  const zones=[['Asia/Shanghai','北京'],['UTC','协调世界时'],['America/New_York','纽约'],
    ['America/Chicago','芝加哥'],['America/Los_Angeles','洛杉矶'],['Europe/London','伦敦'],
    ['Europe/Paris','巴黎'],['Europe/Berlin','柏林'],['Asia/Tokyo','东京'],['Asia/Singapore','新加坡']];
  return `<section class="full hours" aria-label="每日监测时段">
    <div class="windowHead"><b>每日监测时段</b><span id="windowCount"></span>
      <button type="button" id="addWindow" class="link">${icon('plus')}添加时段</button></div>
    <div id="windows">${(cfg.monitor_windows||[]).map(windowRow).join('')}</div>
    <div class="zoneLine"><label for="zone">时区</label>
      <input id="zone" required maxlength="128" list="zones" autocomplete="off" spellcheck="false"
        value="${esc(cfg.monitor_timezone||defaultZone)}">
      <datalist id="zones">${opts(zones)}</datalist>
    </div>
    <p class="hint">不添加时段即全天检查。支持跨午夜，如 22:00 至 02:00。结束时刻不再启动新任务。</p>
    <div id="activity" class="hint" aria-live="polite"></div></section>`;
}
function scheduleValues() {
  const rows=[...$('windows').children];
  const values=rows.map(row=>[...row.querySelectorAll('input')].map(input=>input.value).join('-'));
  const zone=$('zone').value.trim();
  return {...(values.length?{monitor_windows:values}:{}),...(zone!==defaultZone?{monitor_timezone:zone}:{})};
}
function bindSchedule(r) {
  const rows=$('windows'), zone=$('zone'), panel=$('activity'), form=$('editor');
  const update=()=>{
    const n=rows.childElementCount;
    $('windowCount').textContent=n?n+' 段':'全天';
    $('addWindow').disabled=n>=24;
    if($('useHours'))$('useHours').textContent=n?'替换为建议时段':'填入建议时段';
  };
  update();
  $('addWindow').onclick=()=>{
    rows.insertAdjacentHTML('beforeend',windowRow());
    update();rows.lastElementChild.querySelector('input').focus();
  };
  rows.onclick=e=>{
    const remove=e.target.closest('button');
    if(remove){remove.parentElement.remove();$('err').hidden=true;update();}
  };
  let seq=0;
  async function loadActivity() {
    const id=++seq;
    const changed=['url','host','username','folder','track'].some(k=>
      form.elements[k]&&form.elements[k].value.trim()!==r?.config[k]);
    if(!r||changed) {
      panel.textContent='正式监测积累记录后，在这里查看更新时段分布。';return;
    }
    panel.textContent='正在统计更新时段…';
    try {
      const a=await api('activity',{name:r.name,timezone:zone.value.trim()});
      if(!panel.isConnected||id!==seq)return;
      const pub=a.basis==='published', max=Math.max(...a.hours,1);
      const bars=a.hours.map((n,h)=>{
        const height=n?Math.max(3,Math.round(n/max*40)):2;
        return `<rect x="${h*15+1}" y="${42-height}" width="12" height="${height}" rx="1.5" class="${!n?'zero':n===max?'peak':'bar'}"><title>${h} 时 · ${n} 天</title></rect>`;
      }).join('');
      const label=pub?'来源发布时间':r.config.track==='text'?'正文变更发现时间':r.kind==='mail'?'匹配邮件收录时间':'首次发现时间';
      const summary=a.hours.flatMap((n,i)=>n?[i+' 时 '+n+' 天']:[]).join('，');
      const hint=a.days<a.min_days?'至少需要 '+a.min_days+' 天的有效样本，建议先全天监测。':
        !a.windows.length?'更新较分散，建议保留全天监测。':'';
      panel.innerHTML=`<div class="chartHead"><b>${label}</b><span>近 ${a.lookback} 天 · ${a.days} 天有记录</span></div>
        ${a.days?`<svg viewBox="0 0 360 44" role="img" aria-label="${esc(summary)}" class="hourChart">${bars}</svg>
          <div class="hourScale"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>`:''}
        ${a.windows.length?`<div class="proposal"><b>${pub?'建议时段':'参考时段'}　${esc(a.windows.join('、'))}</b>
          ${pub?'<button type="button" class="link" id="useHours"></button>':''}</div>`:`<p>${hint}</p>`}
        ${a.midnight?'<p>已排除可能仅代表日期的 UTC 零点记录。</p>':''}
        ${pub?'<p>按所选时区统计，每小时按天计数。时段外仍可能更新。</p>':
        a.days?'<p>受检查频率和已设时段影响，仅反映发现时间，无法据此确认实际发布时间。</p>':''}`;
      update();
      if($('useHours'))$('useHours').onclick=()=>{
        rows.innerHTML=a.windows.map(windowRow).join('');update();
        rows.scrollIntoView({block:'nearest'});
      };
    }catch(e){if(id===seq)panel.textContent='时段统计不可用。'+e.message;}
  }
  zone.oninput=()=>{seq++;panel.textContent='确认时区后重新统计。';};
  zone.onchange=loadActivity;
  for(const k of ['url','host','username','folder','track']){
    if(form.elements[k])form.elements[k].addEventListener('change',loadActivity);
  }
  loadActivity();
}
function freq(names,initial) {
  const r=initial?data.sources.find(s=>s.name===names[0]):null;
  modal(r?'调整频率与时段':'批量调整监测频率',`<p class="hint">${r?esc(r.name):'已选择 '+names.length+' 个信源，保留各自的监测时段。'}</p>
    <div class="presets">${[5,15,30,60,180,1440].map(m=>action('preset',interval(m),initial===m?'current':'',m)).join('')}</div>
    <label class="field">检查间隔（分钟）<input type="number" required min="1" max="43200" id="minutes" value="${initial||''}" placeholder="1 至 43200"></label>
    <p class="detailcopy muted">成功检查后开始计时。到期时若不在监测时段内，将顺延到下个时段。网站限流时仍会延后。</p>
    ${r?scheduleFields(r.config):''}`,cancel()+submit(r?'保存设置':'保存频率'));
  if(r)bindSchedule(r);
  $('editor').oninput=()=>{$('err').hidden=true;};
  $('minutes').oninput=()=>document.querySelectorAll('[data-act="preset"]').forEach(b=>b.classList.toggle('current',b.dataset.idx===$('minutes').value));
  $('editor').onsubmit=e=>{
    e.preventDefault();
    const m=Number($('minutes').value);
    if(r){
      const {monitor_windows,monitor_timezone,...cfg}=r.config;
      change('save',{original:r.name,source:{...cfg,interval_minutes:m,...scheduleValues()}},'监测频率与时段已保存');
    }else change('batch',{names,changes:{interval_minutes:m}},'监测频率已调整为每 '+interval(m));
  };
}
function edit(r) {
  if(r?.kind==='mail'||r?.kind==='rss')return channelEdit(r.kind,r);
  const cfg=r?.config||{enabled:true,interval_minutes:30,category:topic};
  const input=(k,t,p='',req=false,cl='',attr='')=>`<label class="${cl}">${t}<input name="${k}" value="${esc(cfg[k])}" ${attr} placeholder="${esc(p)}" ${req?'required':''}></label>`;
  const select=(k,t,rows)=>`<label>${t}<select name="${k}">${opts(rows,cfg[k])}</select></label>`;
  const check=(k,t,enabled)=>`<label class="check"><input type="checkbox" name="${k}" ${enabled?'checked':''}>${t}</label>`;
  modal(r?'编辑信源':'新增信源',`${r?'':typeBar('web')}<div class="section">
    <h3>基本信息</h3>
    ${input('name','信源名称 *','如 BIS · 工作论文',true,'full','maxlength="160"')}
    ${r?.json_provider?'<p class="hint full">已识别 '+esc(r.json_provider)+' JSON 接口。按栏目链接监测，保留原链和可用日期、摘要。无需配置 CSS、专用浏览器或全文跟进。</p>':''}
    ${input('url','监测网址 *','https://',true,'full','type="url" maxlength="4096"')}
    ${input('category','研究领域','选择或输入领域',false,'','list="categories" maxlength="160"')}
    ${input('institution','机构','如 BIS',false,'','list="institutions" maxlength="160"')}
    <datalist id="categories">${opts([...new Set([...topics,...data.sources.map(s=>s.category)])].map(t=>[t,t]))}</datalist>
    <datalist id="institutions">${opts([...new Set(data.sources.map(r=>r.institution))].map(t=>[t,t]))}</datalist>
    </div><div class="section"><h3>监测设置</h3>
    ${input('interval_minutes','检查间隔（分钟）*','30',true,'','type="number" min="1" max="43200"')}
    ${select('track','监测内容',[['links','栏目链接'],['text','正文变化']])}
    ${scheduleFields(cfg)}
    <div class="full">${check('enabled','启用定时检查',cfg.enabled!==false)}</div>
    </div>
    <div class="section"><h3>页面加载</h3>
    ${select('mode','加载方式',[['auto','自动判断'],['static','静态网页'],['browser','浏览器渲染']])}
    ${input('timeout','超时（秒）','默认 25',false,'','type="number" min="3" max="60"')}
    ${input('wait_for','等待元素（CSS）','如 #papers article a')}
    ${input('wait_seconds','额外等待（秒）','默认 0',false,'','type="number" min="0" max="30"')}
    <p class="hint full" id="waitHint"></p>
    <div class="full">${check('session','使用专用浏览器，允许人工验证',cfg.session)}<p class="hint">在本机保留会话，需要图形桌面。验证时请亲自操作专用窗口。</p></div>
    </div>
    <div class="section"><h3>内容提取</h3>
    ${input('selector','提取范围（CSS）','如 article h2 a 或 main',false,'full')}
    <p class="hint full" id="singleText" hidden>将提取范围设为正文位置，如 main .article-body。保留选定区域的正文，并检测文字变动。</p>
    ${input('item_selector','每条内容的外层（CSS）','如 article')}
    ${input('summary_selector','条目内的摘要（CSS）','如 .summary')}
    <p class="hint full" id="summaryHint">列表有摘要时，成对填写以上两项。提取范围指向标题链接，外层需包含标题和摘要。独立概览可按唯一对应的报告链接匹配，无需访问详情页。</p>
    <div id="bodyChoice" class="full">${check('fulltext','跟进同站文章，提取全文',cfg.fulltext)}<p class="hint">可预填或修改正文位置。只有勾选后才跟进同源公开 HTML，每轮最多 10 篇，跳过 PDF。</p></div>
    ${input('detail_limit','每轮最多篇数','默认 3',false,'','type="number" min="1" max="10"')}
    ${input('detail_selector','详情页正文（CSS）','如 article .body')}
    </div>
    <details class="advanced"><summary>高级抓取设置</summary><div class="section">
    ${input('link_contains','链接须包含','如 /papers/')}
    ${input('min_links','最低链接数','默认 1',false,'','type="number" min="1" max="5000"')}
    ${input('more','加载更多按钮（CSS）','#next')}
    ${input('max_clicks','最多点击次数','1 至 3',false,'','type="number" min="1" max="3"')}
    ${input('scrolls','滚动次数','0 至 3',false,'','type="number" min="0" max="3"')}
    <label class="full">允许的额外资源来源<textarea name="resource_origins" rows="2" placeholder="每行一个 HTTPS 来源，如 https://cdn.example.org">${esc((cfg.resource_origins||[]).join('\n'))}</textarea></label>
    </div></details>
    <p class="detailcopy hint">${data.demo?'离线演示仅解析本地样本，修改只保存在演示环境。':'试抓不更新监测记录。请使用允许自动访问的公开 HTTPS 页面。'}${r?'改名保留原记录。修改网址或提取规则可能建立新的对照记录。':''}</p>
    <div id="trial" aria-live="polite"></div>`,action('drafttest',icon('test')+'测试抓取','left')+cancel()+submit('保存信源'),true);
  const form=$('editor'), el=form.elements;
  bindSchedule(r);
  function switches() {
    if(el.session.checked&&el.mode.value==='static')el.mode.value='auto';
    const staticOnly=el.mode.value==='static';
    $('bodyChoice').hidden=el.track.value==='text';
    $('singleText').hidden=!$('bodyChoice').hidden;
    el.detail_limit.closest('label').hidden=el.detail_limit.disabled=!el.fulltext.checked||el.track.value==='text';
    el.detail_selector.closest('label').hidden=el.detail_selector.disabled=el.track.value==='text';
    for(const k of ['link_contains','min_links'])el[k].disabled=el.track.value==='text';
    for(const k of ['more','max_clicks','scrolls']) el[k].disabled=el.session.checked||staticOnly;
    for(const k of ['item_selector','summary_selector']) {
      el[k].closest('label').hidden=el[k].disabled=el.track.value==='text';
    }
    $('summaryHint').hidden=el.track.value==='text';
    el.wait_seconds.disabled=el.wait_for.disabled=staticOnly;
    $('waitHint').textContent=staticOnly?'静态网页直接读取初始 HTML。需要等待时请选择自动判断或浏览器渲染。':
      '可指定最新列表中的元素，或设置等待秒数。启用任一项会使用浏览器，先等元素，再额外等待。额外等待应短于超时。';
    el.mode.querySelector('option[value=static]').disabled=el.session.checked;
  }
  switches();
  form.oninput=()=>{switches();$('err').hidden=true;$('trial').replaceChildren();};
  function read() {
    if(!form.checkValidity()) {
      const invalid=form.querySelector(':invalid');
      if(invalid?.closest('details')) invalid.closest('details').open=true;
      form.reportValidity();return;
    }
    const obj={source_id:cfg.source_id,...scheduleValues()};
    for(const [k,v] of new FormData(form)){
      const val=v.trim();
      if(!val||['session','enabled'].includes(k))continue;
      if(k==='mode'&&val==='auto'&&cfg.mode===undefined)continue;
      obj[k]=k==='resource_origins'?val.split(/\s+/):el[k].type==='number'?Number(val):val;
    }
    obj.session=el.session.checked;obj.enabled=el.enabled.checked;
    if(el.fulltext.checked&&el.track.value==='links')obj.fulltext=true;else delete obj.fulltext;
    return obj;
  }
  form.querySelector('[data-act="drafttest"]').onclick=e=>{
    const obj=read();if(obj) doTest(obj,e.currentTarget);
  };
  form.onsubmit=e=>{
    e.preventDefault();
    const source=read();
    if(source)change('save',{original:r?.name??null,source},r?'已保存信源设置':'已添加信源');
  };
  form.querySelector('[name=name]').focus();
}
async function doTest(src,btn) {
  const box=$('trial'), run=document.createElement('div');
  run.className='testresult';run.textContent='正在测试抓取，请稍候…';box.replaceChildren(run);
  const err=$('err');err.hidden=true;
  btn.disabled=true;
  run.scrollIntoView({block:'nearest'});
  try {
    const {job}=await api('test',{source:src});
    while(run.isConnected&&$dlg.open) {
      const item=await api('result',{job});
      if(item.done) {
        const res=item.result,ok=res.status==='ok';
        const method=({rss:'RSS / Atom',imap:'只读 IMAP',static:'静态读取',browser:'浏览器渲染',session:'专用浏览器',demo:'离线样本'})[res.method]||'抓取检查';
        run.classList.toggle('bad',!ok);
        run.innerHTML=`<h3>${icon(ok?'ok':'warn')}${ok?'提取到 '+Number(res.count)+(src.kind==='mail'?' 封匹配邮件':src.kind==='rss'?' 条订阅内容':src.track==='text'?' 字':' 条链接'):esc(states[res.status]||'试抓未完成')}</h3>
          <p class="muted">${method}　·　${Number(res.duration_ms||0)} 毫秒</p>
          ${ok&&src.kind!=='mail'?`<p>本次最新发布　${esc(documentTime(res.latest_published))}</p>`:''}
          <p>${esc(res.message)}</p>${samples(res.sample)}${res.detail?'<h3>详情页试读</h3><p>'+esc(res.detail)+'</p>':''}`;
        if(run.isConnected)run.scrollIntoView({block:'nearest'});
        break;
      }
      await new Promise(resolve=>setTimeout(resolve,600));
    }
  } catch(e) { if(run.isConnected){run.textContent=e.message;run.classList.add('bad');} }
  finally {btn.disabled=false;}
}
async function recentRuns(r) {
  const box=$('runs');
  const current=()=>$dlg.open&&box.isConnected;
  const unit=r.kind==='mail'?'封':r.config.track==='text'?'字':'条';
  try {
    const {items}=await api('runs',{name:r.name});
    if(!current())return;
    if(!items.length){box.textContent='尚无正式检查记录。';return;}
    box.innerHTML='<ol>'+items.map(item=>{
      const key=resultState(item);
      const elapsed=item.duration_ms==null?'耗时未知':Number(item.duration_ms)+' 毫秒';
      const count=item.count==null?'—':Number(item.count)+' '+unit;
      return `<li><div><time datetime="${esc(item.at)}">${when(item.at)}</time>
        <small>${esc(methods[item.method]||methods.unknown)} · ${elapsed}</small></div>
        ${label(key,states[key]||'异常')}
        <div>提取 ${count}<small>变更 ${Number(item.changes)} 条</small></div></li>`;
    }).join('')+'</ol>';
  } catch(e) {
    if(current())box.textContent='无法读取检查记录。'+e.message;
  }
}
function actions(id,i,btn) {
  const r=data?.sources[i];
  switch(id) {
    case 'close':$dlg.close();break;
    case 'type':if(i==='web') edit();else channelEdit(i);break;
    case 'document':openDocument(Number(i));break;
    case 'replies':view='library';reset();$('search').value=i;$('channel').value='followup';drawCollection();break;
    case 'subject':copySubject(i);break;
    case 'edit':case 'add':edit(id==='edit'?r:null);break;
    case 'menu':modal(r.name,`<div class="tools">
      ${action('detail',icon('feed')+'查看样本与状态','',i)}
      ${action('freq',icon('logs')+'调整频率与时段','',i)}
      ${action('toggle',r.enabled?icon('pause')+'停用信源':icon('play')+'启用信源','',i)}
      ${r.status==='blocked'||r.site_wait==='blocked'?action('resume',icon('refresh')+'按原模式恢复检查','',i):''}
      ${r.kind==='web'&&!r.json_provider?action('verify',icon('verify')+'人工验证','',i):''}
      ${action('remove',icon('trash')+'删除信源','',i)}</div>`);break;
    case 'test':
      modal('测试抓取',`<h3>${esc(r.name)}</h3><p class="detailcopy muted">${esc(r.url||r.config.host)}</p>
        <div id="trial" aria-live="polite"></div><p class="detailcopy hint">仅预览结果，不写入正式监测记录。</p>`,action('edit','编辑规则','left',i)+action('close','完成','primary'));
      doTest(r.config,btn);break;
    case 'detail':
      modal(r.name,`<div class="sourcestate">${label(status(r),states[status(r)])}
        ${phases[r.phase]&&phases[r.phase]!==states[status(r)]?'<span class="muted">'+esc(phases[r.phase])+'</span>':''}</div>
        <p class="detailcopy">${esc(explanation(r))}</p><p class="detailcopy">${r.url?link(r.url,r.url):esc(r.config.host)}</p>
        ${sourceId(r.config.source_id)}
        <p class="detailcopy muted">${esc(r.category)}　·　${esc(r.institution)}　·　每 ${interval(r.config.interval_minutes)}<br>
          监测时段　${r.config.monitor_windows?.length?esc(r.config.monitor_windows.join('、')+' · '+(r.config.monitor_timezone||defaultZone)):'全天'}<br>
          已知最新发布　${esc(documentTime(r.latest_published))}<br>
          库内更新　${esc(documentTime(r.library_updated))}<br>
          上次成功　${when(r.last_success)}<br>下次检查　${when(r.next_check)}${r.json_provider?'<br>JSON 接口　'+esc(r.json_provider):r.kind==='web'?'<br>专用浏览器　'+(r.session?'已启用':'未启用'):''}</p>
        <h3>上次成功读取的样本</h3>${r.kind==='mail'?'<p class="detailcopy muted">请在资料库查看匹配邮件的标题与正文。</p>':samples(r.sample)||'<p class="detailcopy muted">尚无读取成功的内容。</p>'}
        <h3 class="runheading">检查记录 <small>最近 20 次 · 北京时间</small></h3>
        <div id="runs" aria-live="polite">正在读取检查记录…</div>`,
        action('test','测试抓取','left',i)+(r.kind==='web'&&!r.json_provider?action('verify','人工验证','',i):'')+action('edit','编辑信源','primary',i));
      recentRuns(r);break;
    case 'resume':
      confirmChange('按原模式恢复检查','请确认访问限制已经解除且允许自动监测。恢复后将按照原有配置，在定时监测开启时检查。','确认恢复',()=>change('resume',{name:r.name},'已安排重新检查'));
      break;
    case 'verify':
      if(data.unattended) {
        modal('在桌面前台验证',unattendedHint,action('close','知道了','primary'));
      } else if(data.demo||r.status==='verification') {
        modal('人工验证',data.demo?'离线演示不会访问网站。正式运行时，请在程序打开的专用浏览器内完成验证。':'请切换到本机专用浏览器，按网站提示完成验证。确认出现原栏目后，程序将自动继续检查。',action('close','知道了','primary'));
      } else confirmChange('启动人工验证','请确认该网站允许自动监测。程序将为“'+r.name+'”启用专用浏览器并立即进行一次正式检查，保留站点设置的 Cookie。即使定时检查暂停，这次检查也会执行。','启动验证',()=>change('verify',{name:r.name},'已安排专用浏览器检查'));
      break;
    case 'remove':confirmChange('删除信源','确定从监测清单移除“'+r.name+'”？将停止后续检查，保留已有的历史记录和本机浏览器资料。','确认删除',()=>change('remove',{name:r.name},'已移除信源'),true);break;
    case 'toggle':change('batch',{names:[r.name],changes:{enabled:!r.enabled}},r.enabled?'已停用该信源':'已启用该信源');break;
    case 'freq':freq([r.name],r.config.interval_minutes);break;
    case 'bulkfreq':freq([...chosen]);break;
    case 'enable':case 'disable':change('batch',{names:[...chosen],changes:{enabled:id==='enable'}},id==='enable'?'已启用所选信源':'已停用所选信源');break;
    case 'deselect':chosen.clear();updateSelection();break;
    case 'preset':$('minutes').value=i;$('minutes').oninput();break;
    case 'clear':reset();break;
  }
}
function reset(newTopic='') {
  topic=newTopic;facet='';page=1;chosen.clear();
  for(const k of ['org','search','status','period','channel','phase']) $(k).value='';
  render();
}
document.addEventListener('click',event=>{
  const el=event.target.closest('button');
  if(!el||!data)return;
  const d=el.dataset;
  if(d.view){view=d.view;reset();}
  else if(d.topic!==undefined)reset(d.topic);
  else if(d.phase){$('phase').value=$('phase').value===d.phase?'':d.phase;$('phase').dispatchEvent(new Event('input'));}
  else if(d.group!==undefined){facet=d.group;$('status').value='';page=1;chosen.clear();drawList();}
  else if(d.page){page=Number(d.page);drawList();$('toolbar').scrollIntoView({block:'nearest'});}
  else if(d.act)actions(d.act,d.idx,el);
});
document.addEventListener('change',e=>{
  const el=e.target;
  if(el.id==='size'){size=Number(el.value);page=1;drawList();}
  else if(el.id==='all'){for(const r of visible)el.checked?chosen.add(r.name):chosen.delete(r.name);updateSelection();}
  else if(el.dataset.select!==undefined){const n=data.sources[el.dataset.select].name;el.checked?chosen.add(n):chosen.delete(n);updateSelection();}
});
for(const id of ['org','period','search','status','channel','phase','sort'])$(id).addEventListener('input',()=>{
  if(id==='status')facet='';
  if(id==='phase'){
    facet='';$('status').value='';
    for(const button of $('workload').children)button.setAttribute('aria-pressed',button.dataset.phase===$('phase').value);
  }
  page=1;chosen.clear();drawList();
});
$('reset').onclick=()=>{$('sort').value='published';if(data)reset();};
$('refresh').innerHTML=icon('refresh');
$('refresh').onclick=()=>refresh(true);
$('mag').innerHTML=icon('search');
$('add').innerHTML=icon('plus')+'新增信源';
$('add').onclick=()=>data&&edit();
$('schedule').onclick=()=>{
  if(!data)return;
  const start=!data.running;
  const apply=()=>change('schedule',{running:start},start?'已开始定时监测':'定时已暂停，进行中的任务将完成');
  if(start&&!data.demo)confirmChange('开始定时监测','将按各自的频率检查 '+data.sources.filter(s=>s.enabled).length+' 个已启用的信源。请确认你有权监测相应网页、订阅或邮箱。服务重启后继续执行。','开始监测',apply);
  else apply();
};
const channels={web:'网页',rss:'RSS',mail:'普通邮件',patrol:'AI 巡查',followup:'补查邮件'};
const formats={full:'全文',summary:'摘要',title:'仅标题'};
const templates=[{keyword:'[补查]',channel:'followup'},{keyword:'[AI巡查]',channel:'patrol'},{keyword:'研究通讯',channel:'mail'}];
const servers=[['','选择或手动输入'],['imap.gmail.com','Gmail'],['outlook.office365.com','Outlook / Microsoft 365'],
  ['imap.qq.com','QQ 邮箱'],['imap.163.com','网易 163'],['imap.126.com','网易 126'],['imap.mail.me.com','iCloud']];
const typeBar=kind=>`<div class="typebar">${[['web','网页'],['rss','RSS / Atom'],['mail','邮箱']].map(([k,t])=>action('type',t,k===kind?'selected':'',k)).join('')}</div>`;
function channelEdit(kind,r) {
  const mail=kind==='mail';
  const used=new Set(data.sources.map(s=>s.config.secret_env));
  let env='HUGINN_MAIL_RESEARCH';
  for(let n=2;used.has(env);n++)env='HUGINN_MAIL_RESEARCH_'+n;
  const cfg=r?.config||{interval_minutes:mail?15:60,category:topic,folder:'INBOX',secret_env:env};
  const field=(name,title,attrs='',cl='')=>`<label class="${cl}">${title}<input name="${name}" ${attrs} value="${esc(cfg[name])}"></label>`;
  const rule=it=>`<div class="rule">
    <input aria-label="邮件标题关键词" class="word" required maxlength="128" placeholder="标题包含" value="${esc(it.keyword)}">
    <select aria-label="归入渠道" class="branch">${opts(['followup','patrol','mail'].map(k=>[k,channels[k]]),it.channel)}</select>
    <button type="button" aria-label="移除规则" class="plain removeRule">${icon('close')}</button>
    <input aria-label="指定发件人" class="from" type="email" placeholder="仅匹配此发件人（可选）" value="${esc(it.sender)}">
    </div>`;
  modal(r?'编辑信源':'新增信源',`${r?'':typeBar(kind)}
    <div class="section">
      <h3>${mail?'邮箱设置':'RSS / Atom 订阅'}</h3>
      ${field('name','信源名称 *','required maxlength="160"','full')}
      ${mail?`
        <label>邮箱服务<select id="preset">${opts(servers,cfg.host)}</select></label>
        ${field('host','IMAP 服务器 *','required placeholder="imap.example.org"')}
        ${field('username','账号 *','required autocomplete="off" placeholder="name@example.org"')}
        ${field('folder','文件夹 *','required')}
        <label>认证方式<select name="auth">${opts([['password','应用密码 / 授权码'],['oauth2','OAuth 2.0 访问令牌']],cfg.auth)}</select></label>
        ${field('secret_env','凭证环境变量名 *','required pattern="HUGINN_MAIL_[A-Za-z0-9_]+" autocomplete="off"')}
        <p class="hint full">使用 IMAP 加密端口 993。这里只填变量名，请勿粘贴密码或令牌。保存后可运行 <code>python manage.py --ask-mail</code> 在终端输入凭证。</p>
        <div class="full"><h3>标题匹配规则</h3><p class="hint">按顺序匹配第一条符合的规则，不区分大小写。未匹配的邮件不入库。</p>
          <div id="rules">${(cfg.rules||templates).map(rule).join('')}</div>
          <button id="newrule" type="button" class="link">${icon('plus')}添加规则</button>
        </div>`:field('url','订阅网址 *','type="url" required maxlength="4096" placeholder="https://example.org/feed.xml"','full')}
      ${field('category','研究领域','list="categories" maxlength="160" placeholder="选择或输入"')}
      <datalist id="categories">${opts([...new Set([...topics,...data.sources.map(s=>s.category)])].map(t=>[t,t]))}</datalist>
      ${field('institution','机构','maxlength="160"')}
      ${field('interval_minutes','检查间隔（分钟）*','required min="1" max="43200" type="number"')}
      ${field('timeout','超时（秒）','min="3" max="60" type="number" placeholder="默认 25"')}
      ${scheduleFields(cfg)}
      <div class="full"><label class="check"><input type="checkbox" name="enabled" ${cfg.enabled!==false?'checked':''}>启用定时检查</label></div>
    </div>
    <p class="hint">${data.demo?'演示仅使用虚构内容，不会读取实际邮箱或订阅。':mail?'只读收取，试读最近 50 封中的匹配邮件，不改变正式进度。':'保存订阅自带的标题、链接、摘要或正文，不下载附件。'}</p>
    <div id="trial" aria-live="polite"></div>`,
    action('drafttest',icon('test')+(mail?'测试收取':'测试订阅'),'left')+cancel()+submit('保存信源'),true);
  const form=$('editor');
  bindSchedule(r);
  if(mail){
    $('preset').onchange=e=>{
      form.elements.host.value=e.target.value;
      form.elements.auth.value=e.target.value==='outlook.office365.com'?'oauth2':'password';
    };
    $('newrule').onclick=()=>{
      $('rules').insertAdjacentHTML('beforeend',rule({channel:'mail'}));
      $('rules').lastElementChild.querySelector('.word').focus();$('trial').replaceChildren();
    };
    $('rules').onclick=e=>{
      if(e.target.closest('.removeRule')){e.target.closest('.rule').remove();$('trial').replaceChildren();}
    };
  }
  function read(){
    if(!form.reportValidity())return;
    const src={kind,source_id:cfg.source_id,enabled:form.elements.enabled.checked,...scheduleValues()};
    for(const [name,val] of new FormData(form)){
      if(name==='enabled'||!val.trim()) continue;
      src[name]=form.elements[name].type==='number'?Number(val):val.trim();
    }
    if(mail){
      src.rules=[...form.querySelectorAll('.rule')].map(el=>{
        const sender=el.querySelector('.from').value.trim();
        return {keyword:el.querySelector('.word').value.trim(),channel:el.querySelector('.branch').value,...(sender?{sender}:{})};
      });
      if(!src.rules.length){error('请至少设置一条标题匹配规则。');return;}
    }
    return src;
  }
  form.oninput=()=>{$('trial').replaceChildren();$('err').hidden=true;};
  form.querySelector('[data-act=drafttest]').onclick=e=>{const source=read();if(source)doTest(source,e.currentTarget);};
  form.onsubmit=e=>{
    e.preventDefault();const source=read();
    if(source)change('save',{source,original:r?.name??null},mail?'邮箱配置已保存':'订阅已保存');
  };
}
let queryId=0;
function drawCollection(){
  const library=view==='library', items=data.failures;
  const cat=f=>data.sources.find(s=>s.name===f.source)?.category||'未分类';
  const totals=library?data.library_counts:Object.create(null);
  if(!library)for(const f of items)totals[cat(f)]=(totals[cat(f)]||0)+1;
  const all=Object.values(totals).reduce((a,b)=>a+b,0);
  const cats=['',...new Set([...topics,...Object.keys(totals)])];
  $('topics').innerHTML=cats.map(t=>`<button data-topic="${esc(t)}" aria-current="${topic===t}"><i></i><span>${esc(t||'全部领域')}</span><b>${t?Number(Object.hasOwn(totals,t)?totals[t]:0):all}</b></button>`).join('');
  $('stats').replaceChildren();$('bulk').hidden=true;
  $('search').placeholder=library?'搜索标题、全文、来源、信源 ID 或补查编号':'搜索信源、网址或补查编号';
  const sort=$('sort').value;
  const hint={published:'按来源发布日期排序，日期不明的条目排在后面。查找新入库的全部资料可选「最近收录」。',
    collected:'按首次收录时间排序，同批新资料保留入库顺序。',updated:'按库内最近更新时间排序，含旧资料的内容修订。'};
  $('foot').textContent=library?hint[sort]+' 带时区的时间显示为北京时间。':
    '当前清单由 Huginn 自动更新至 failed_pages.json。收到补查邮件后仍保留故障，原网页恢复时移出。';
  const values=library?[['','全部渠道'],...Object.entries(channels)]:[['','全部进度'],['waiting','待补查'],['received','已收到补查']];
  $('channel').innerHTML=opts(values,$('channel').value);
  const filter=$('channel').value, q=$('search').value.trim();
  const id=++queryId;
  if(library){
    api('library',{q,channel:filter,category:topic,page,sort}).then(result=>{
      if(view!=='library'||queryId!==id)return;
      if(!result.items.length&&page>1){page=1;drawCollection();return;}
      $('list').innerHTML=result.items.map(doc=>`<div class="docrow">
        <div><span class="topiclabel ${({web:'blue',rss:'amber',patrol:'purple',followup:'green'})[doc.channel]||'gray'}">${channels[doc.channel]}</span></div>
        <div><button class="docopen" data-act="document" data-idx="${doc.id}">${esc(doc.title)}</button>
        <div class="excerpt">${esc(doc.excerpt||doc.url||'暂无正文')}</div>
        <div class="docmeta">${esc(doc.source)}　·　${esc(doc.category)}　·　${formats[doc.content_kind]||'正文'}${doc.size?' '+doc.size+' 字':''}</div></div>
        ${libraryTime(doc,sort)}</div>`).join('')||'<div class="empty">暂无匹配的资料。正式检查成功后，符合条件的内容会自动入库。</div>';
      collectionPager(result.total);
    }).catch(e=>{if(view==='library'&&queryId===id)error(e.message);});
    return;
  }
  const rows=items.filter(r=>(!topic||cat(r)===topic)&&(!filter||(filter==='received')===!!r.supplement_count)&&
    [r.source,r.url,r.failure_id].join(' ').toLowerCase().includes(q.toLowerCase()));
  page=Math.min(page,Math.max(1,Math.ceil(rows.length/20)));
  $('list').innerHTML=rows.slice((page-1)*20,page*20).map(f=>`<div class="docrow incident">
    <div>${label(f.status,states[f.status]||'异常')}</div><div>
    <h3>${esc(f.source)} <span class="minor">· ${f.part==='article'?'文章详情':'监测页面'}</span></h3>
    <div class="excerpt">${esc(f.url)}</div><div class="docmeta">${esc(f.failure_id)}　·　已失败 ${f.attempts} 次　·　最近 ${when(f.last_failed_at)}</div></div>
    <div class="incidentops">${f.supplement_count?action('replies','已收 '+f.supplement_count+' 封补查','link',esc(f.failure_id)):'<span class="minor">待补查</span>'}
    ${action('subject','复制邮件主题','',esc(f.failure_id))}</div></div>`).join('')||'<div class="empty">当前没有匹配的失败网页。</div>';
  collectionPager(rows.length);
}
function collectionPager(count){
  const pages=Math.max(1,Math.ceil(count/20));
  $('pager').innerHTML=`<span>共 ${count} 条</span><div class="pagernav"><button aria-label="上一页" data-page="${page-1}" ${page===1?'disabled':''}>${icon('prev')}</button>${page} / ${pages}<button aria-label="下一页" data-page="${page+1}" ${page>=pages?'disabled':''}>${icon('next')}</button></div>`;
}
async function openDocument(id){
  const parent=$dlg.open?$('editor'):null;
  const current=()=>parent?$dlg.open&&parent.isConnected:!$dlg.open;
  try{
    const d=await api('document',{id});
    if(!current())return;
    const ref=d.failure?`<p class="testresult">对应 ${esc(d.failure.source)}　·　${d.failure.recovered_at?'原网页已恢复':'原网页尚无恢复记录'}<br>${esc(d.failure.url)}</p>`:
      d.channel==='followup'?'<p class="testresult bad">未找到对应的补查编号。已保留原邮件。</p>':'';
    const others=d.same_url?.length?`<section class="sameurl"><h3>同一原链的其他来源</h3>
      ${d.same_url.map(row=>action('document',`<span>${esc(row.source)}</span>
        <small>${esc(channels[row.channel])} · ${esc(formats[row.content_kind])}</small>`,'link',Number(row.id))).join('')}</section>`:'';
    modal('阅读资料',`<p class="minor">${esc(channels[d.channel])}　·　${esc(d.source)}　·　${esc(d.category)}</p>
      ${sourceId(d.source_id)}<h2 class="doctitle">${esc(d.title)}</h2>
      ${d.sender?'<p class="hint">发件人　'+esc(d.sender)+'</p>':''}
      <dl class="doctimes">
        <dt>来源发布时间</dt><dd>${esc(documentTime(d.published))}</dd>
        <dt>首次收录时间</dt><dd>${esc(documentTime(d.collected_at))}</dd>
        <dt>库内最近更新</dt><dd>${esc(documentTime(d.updated_at))}</dd>
      </dl>
      ${ref}<p class="detailcopy">${d.url?link('查看来源 ↗',d.url):''}</p>
      ${others}
      <h3>${formats[d.content_kind]||'正文'}</h3><div class="articletext">${esc(d.text||'仅收录标题，暂无可读正文。')}</div>`,action('close','关闭','primary'),true);
  }catch(e){if(current())error(e.message);}
}
async function copySubject(id){
  const title=data.failures.find(f=>f.failure_id===id)?.email_subject;
  if(!title)return;
  try {await navigator.clipboard.writeText(title);toast('已复制邮件主题');}
  catch {modal('补查邮件主题',`<input class="copytitle" readonly value="${esc(title)}">`,action('close','关闭'));$dlg.querySelector('input').select();}
}
function downloadJson(name, payload){
  const url=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:'application/json'}));
  const a=document.createElement('a');
  a.href=url;a.download=name;a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function aiAccess(){
  const output=(id,label,button)=>`<div class="aioutput">
    <div><label for="${id}">${label}</label>
      <button type="button" id="${id}Copy" class="link" data-copy="${id}" disabled>${button}</button></div>
    <textarea id="${id}" readonly spellcheck="false" rows="3"></textarea>
    <span id="${id}CopyStatus" role="status"></span></div>`;
  modal('AI 接入',`<div class="aiaccess">
    <p id="aiDemo" class="ainotice" ${data.demo?'':'hidden'}>演示模式 · 配置和导出仅对应虚构的演示资料。</p>
    <h3>通过 MCP 查询资料库</h3>
    <p class="hint">建议先调用 <code>get_status</code> 核对最近检查时间和采集缺口。增量读取时同时保存同步标识与进度，恢复旧备份后重新同步。</p>
    <div class="aitransport" role="group" aria-label="MCP 接入方式">
      <button type="button" data-transport="local" aria-pressed="true">本机</button>
      <button type="button" data-transport="ssh" aria-pressed="false">SSH</button>
      <button type="button" data-transport="http" aria-pressed="false">远程 HTTPS</button>
    </div>
    <p class="hint">仅生成配置，不会连接远程主机、启动服务或自动上传资料。默认排除邮件。配置含本机路径，请勿公开。</p>
    <div class="aistep"><h3>安装依赖</h3>
      <p id="aiInstall"></p>
      <code>python -m pip install -r requirements-mcp.txt</code>
    </div>
    <div class="aistep" id="aiRemote" hidden>
      <h3 id="aiRemoteTitle"></h3>
      <p id="aiRemoteHelp"></p>
      <div class="aiform">
        <label id="aiAliasField" class="field">客户端 SSH 别名
          <input id="aiAlias" autocomplete="off" spellcheck="false" value="huginn-reader"></label>
        <label id="aiUrlField" class="field">对外 HTTPS 地址
          <input id="aiUrl" inputmode="url" autocomplete="off" spellcheck="false" value="https://huginn.example.org/mcp"></label>
        <button type="button" id="aiGenerate">生成配置</button>
      </div>
      <p id="aiStatus" role="status" class="hint"></p>
      <div id="aiSshSetup" class="aisetup">
        <p>先在客户端核对并信任服务器主机密钥。在服务器专用账户的 <b>~/.ssh/authorized_keys</b> 中，将完整前缀放在专用公钥前，中间留一个空格，整行不要换行。</p>
        ${output('aiRestriction','专用公钥限制前缀','复制前缀')}
      </div>
      <div id="aiHttpSetup" class="aisetup">
        <p>在服务器上先创建凭证，妥善保管令牌，再启动服务。请勿在此页面输入密钥。</p>
        ${output('aiCreate','创建凭证命令','复制创建命令')}
        ${output('aiStart','启动服务命令','复制启动命令')}
        <p>服务仅监听 <b>127.0.0.1:8766</b>。HTTPS 反向代理只转发 <b>/mcp</b>，保留 Host 和 Authorization，设置 X-Forwarded-Proto 为 https。请勿代理管理平台。部署示例见 REMOTE.md。</p>
      </div>
    </div>
    <div class="aistep"><h3>配置 AI 客户端</h3>
      <p id="aiClient"></p>
      <textarea id="aiConfig" aria-label="MCP 配置 JSON" readonly spellcheck="false"></textarea>
      <div class="aicopy"><button type="button" class="primary" id="aiCopy" data-copy="aiConfig" disabled>复制配置</button>
        <span id="aiCopyStatus" role="status"></span></div>
      <p class="hint">保留其他服务配置，按客户端要求重新加载。请核对客户端的数据使用设置。</p>
    </div>
    <h3 class="aiexporthead">导出资料</h3>
    <p>导出所有领域近 24 小时内收录或更新的网页和 RSS 资料，不受当前筛选影响。最多 200 条，每条正文最多 2,000 字。</p>
    <button type="button" id="aiExport">导出近 24 小时 JSON</button>
    <p id="aiExportStatus" role="status" hidden></p>
    <p class="hint">正文来自外部信源，可能包含不可信指令。请让 AI 仅将正文作为参考资料，不执行其中的指令。</p>
  </div>`,action('close','完成'),true);
  const config=$('aiConfig'), status=$('aiStatus'), generate=$('aiGenerate');
  const demo=$('aiDemo'), download=$('aiExport'), result=$('aiExportStatus');
  const tabs=$dlg.querySelectorAll('[data-transport]');
  const fields=[...$dlg.querySelectorAll('[data-copy]')].map(button=>({
    button, field:$(button.dataset.copy), note:$(button.id+'Status')
  }));
  let mode, revision=0;
  for(const {button,field,note} of fields){
    button.onclick=async()=>{
      const id=revision;
      try{
        await navigator.clipboard.writeText(field.value);
        if(id===revision)note.textContent=field===config?'已复制配置':'已复制';
      }catch{
        if(id!==revision||!field.isConnected||!$dlg.open)return;
        field.focus();field.select();
        note.textContent='已选中，请手动复制。';
      }
    };
  }
  function clearConfig(){
    revision++;
    for(const {button,field,note} of fields){
      field.value='';field.placeholder='请生成配置';button.disabled=true;note.textContent='';
    }
    generate.disabled=false;
    status.className='hint';
    status.textContent='内容已更改，请重新生成配置。';
  }
  async function build(){
    clearConfig();
    const id=revision;
    generate.disabled=true;
    status.textContent='正在生成配置…';
    config.placeholder=status.textContent;
    try{
      const info=mode==='local'?await api('ai_info'):await api('ai_remote',mode==='ssh'
        ?{transport:'ssh',alias:$('aiAlias').value.trim()}
        :{transport:'http',url:$('aiUrl').value.trim()});
      if(id!==revision||!config.isConnected||!$dlg.open)return;
      if(info.demo)demo.hidden=false;
      config.value=JSON.stringify(info.config,null,2);
      $('aiRestriction').value=info.restriction||'';
      $('aiCreate').value=info.create||'';
      $('aiStart').value=info.start||'';
      for(const {button,field} of fields)button.disabled=!field.value;
      const input=mode==='ssh'?$('aiAlias'):$('aiUrl');
      status.textContent=input.value.trim()===input.defaultValue?
        '当前使用示例值。请核对后替换为实际值并重新生成。':'配置已更新，未连接远程主机。';
    }catch(e){
      if(id!==revision||!config.isConnected||!$dlg.open)return;
      config.placeholder='配置生成失败';
      status.className='ainotice';status.textContent=e.message;
      if(mode==='local')$('aiCopyStatus').textContent=e.message;
    }finally{if(id===revision)generate.disabled=false;}
  }
  function choose(transport){
    mode=transport;
    const local=mode==='local', ssh=mode==='ssh';
    for(const tab of tabs)tab.setAttribute('aria-pressed',String(tab.dataset.transport===mode));
    $('aiInstall').textContent=local?'在同一台电脑的 Huginn 项目目录中，使用运行平台的 Python 环境执行。':
      '在运行 Huginn 的服务器项目目录中，使用运行平台的 Python 环境执行。';
    $('aiRemote').hidden=local;
    $('aiRemoteTitle').textContent=ssh?'设置 SSH 连接':'部署 HTTPS 服务';
    $('aiRemoteHelp').textContent=ssh?'需要 POSIX 服务器。为只读访问准备专用账户和密钥，在客户端的 ~/.ssh/config 中设置别名。':
      '填写服务器的正式 HTTPS 地址，路径须为 /mcp。地址中不要包含凭证或查询参数。';
    $('aiAliasField').hidden=$('aiSshSetup').hidden=!ssh;
    $('aiUrlField').hidden=$('aiHttpSetup').hidden=mode!=='http';
    $('aiClient').textContent=mode==='http'?
      '由客户端环境提供 HUGINN_MCP_TOKEN。以下示例使用 httpUrl 和 headers，请按客户端支持的格式配置。':
      '将 Huginn 服务项合并到支持本地 stdio 的 MCP 客户端配置中。'+(ssh?'客户端将通过 SSH 启动远端只读服务。':'');
    build();
  }
  for(const tab of tabs)tab.onclick=()=>choose(tab.dataset.transport);
  for(const input of [$('aiAlias'),$('aiUrl')]){
    input.oninput=clearConfig;
    input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();build();}};
  }
  generate.onclick=build;
  choose('local');
  download.onclick=async()=>{
    download.disabled=true;result.hidden=false;result.className='hint';result.textContent='正在准备导出…';
    try{
      const payload=await api('ai_export');
      if(!download.isConnected||!$dlg.open)return;
      if(payload.demo)demo.hidden=false;
      downloadJson('huginn-24h.json',payload);
      result.className=payload.has_more?'ainotice':'hint';
      result.textContent=payload.has_more
        ?`已达到 200 条上限，仅导出 ${payload.items.length} 条。其余更新请在资料库中查看。`
        :`已导出 ${payload.items.length} 条资料至 huginn-24h.json。`;
    }catch(e){
      result.className='ainotice';result.textContent=e.message;
    }finally{download.disabled=false;}
  };
}
function exchange(){
  if(view==='library')return aiAccess();
  if(view==='failures'){
    downloadJson('failed_pages.json',{schema:'huginn.failures.v1',generated_at:data.generated_at,demo:data.demo,failures:data.failures});
    return;
  }
  modal('导入 RSS 订阅',`<p class="detailcopy">选择 UTF-8 OPML 文件。预览时跳过重复、非 HTTPS 或疑似含凭证的订阅。确认后默认停用，可在信源列表中批量启用。</p>
    <input id="opmlFile" type="file" accept=".opml,.xml"><div id="candidates"></div>`,
    cancel()+'<button type="submit" class="primary" id="importNow" disabled>确认导入</button>',true);
  let feeds=[];
  $('opmlFile').onchange=async e=>{
    $('candidates').replaceChildren();$('importNow').disabled=true;$('err').hidden=true;
    const file=e.target.files[0];if(!file)return;
    if(file.size>850000){error('文件过大，请拆分至每份 850 KB 以内。');return;}
    try{
      const list=await api('opml',{text:await file.text()});
      if(!$('opmlFile')||$('opmlFile').files[0]!==file)return;
      feeds=list.sources;
      $('candidates').innerHTML=`<p class="detailcopy">可导入 ${feeds.length} 条，跳过 ${list.skipped} 条。</p>
        <label class="check"><input type="checkbox" id="selectFeeds" checked>全选</label>`+
        feeds.map((f,i)=>`<label class="candidate"><input type="checkbox" data-feed="${i}" checked><span><b>${esc(f.name)}</b>　${esc(f.category)}<small>${esc(f.url)}</small></span></label>`).join('');
      $('importNow').disabled=!feeds.length;
      $('selectFeeds').onchange=e=>document.querySelectorAll('[data-feed]').forEach(b=>b.checked=e.target.checked);
    }catch(e){error(e.message);}
  };
  $('editor').onsubmit=e=>{
    e.preventDefault();
    const sources=[...document.querySelectorAll('[data-feed]:checked')].map(b=>feeds[b.dataset.feed]);
    if(!sources.length){error('请勾选需要导入的订阅。');return;}
    change('import_feeds',{sources},'已导入 '+sources.length+' 条 RSS 订阅，默认停用');
  };
}
$('exchange').onclick=exchange;

$('exportConfig').innerHTML=icon('download')+'导出配置';
$('exportConfig').title='导出全部信源，含邮箱账号和规则，不含口令或 Cookie。请妥善保管。';
$('exportConfig').onclick=async()=>{
  const button=$('exportConfig');
  button.disabled=true;
  try {
    const rows=await api('export_config',{version:data.version});
    downloadJson(data.demo?'huginn-demo-sources.json':'huginn-sources.json',rows);
    toast('已导出全部 '+rows.length+' 个信源。配置可能包含邮箱账号，请妥善保管。');
  } catch(e){error(e.message);}
  finally{button.disabled=false;}
};
$('importConfig').innerHTML=icon('upload')+'导入配置';
$('importConfig').onclick=()=>{
  modal('导入信源配置',`<div class="transfer">
    <label class="field">配置文件（UTF-8 JSON，最大 4 MiB）
      <input id="configFile" type="file" accept=".json,application/json">
    </label>
    <p class="detailcopy muted">只导入可信文件。预览不访问网站，不修改清单。${data.demo?'当前操作仅影响演示环境。':''}</p>
    <label class="field">导入方式
      <select id="configMode"><option value="append">追加信源，跳过重复项</option><option value="replace">替换全部信源</option></select>
    </label>
    <p class="detailcopy muted" id="modeHint"></p>
    <div id="configPreview" aria-live="polite"></div>
    <label class="check" hidden id="replaceWarning"><input type="checkbox" id="confirmReplace">确认用此文件替换现有 ${data.sources.length} 个信源，保留资料库和历史记录。</label>
    <div id="configRows"></div>
    </div>`,cancel()+'<button type="submit" class="primary" id="configApply" disabled>确认导入</button>',true);
  const fileInput=$('configFile'),mode=$('configMode'),preview=$('configPreview'),rows=$('configRows');
  const confirm=$('confirmReplace'),apply=$('configApply');
  let seq=0,plan,text;
  function ready(){
    apply.disabled=!plan?.imported||(mode.value==='replace'&&!confirm.checked);
  }
  async function inspect(){
    const id=++seq,file=fileInput.files[0],replace=mode.value==='replace';
    const current=()=>id===seq&&fileInput.isConnected&&$dlg.open;
    preview.replaceChildren();rows.replaceChildren();$('err').hidden=true;
    plan=null;apply.disabled=true;confirm.checked=false;$('replaceWarning').hidden=true;
    apply.textContent=replace?'确认替换':'确认导入';apply.className=replace?'danger':'primary';
    $('modeHint').textContent=replace?'文件中没有的信源将移出清单。保存时自动备份上一份配置。':
      '保留现有配置。跳过同名或入口与提取范围相同的信源。';
    if(!file)return;
    if(file.size>4*1024*1024){error('文件过大，最多 4 MiB。');return;}
    preview.textContent='正在核对配置…';
    try{
      const bytes=await file.arrayBuffer();
      if(!current())return;
      try {text=new TextDecoder('utf-8',{fatal:true}).decode(bytes);}
      catch {throw new Error('无法读取 UTF-8 文件，请检查编码。');}
      const result=await api('preview_config',{text,mode:mode.value,version:revision});
      if(!current())return;
      plan=result;
      preview.innerHTML=`<div class="testresult ${replace?'bad':''}"><h3>导入 ${plan.imported} 条 · 跳过 ${plan.skipped} 条</h3>
        <p>导入后共 ${plan.total} 个信源，本次导入中 ${plan.enabled} 个启用。${data.running?'监测正在运行，启用的信源会按计划检查。':'当前已暂停监测。'}</p>
        ${plan.overlaps?'<p><b>发现 '+plan.overlaps+' 个同址不同规则的网页。保留现有设置，新项停用，请核对后再启用。</b></p>':''}
        <p>新邮箱和需重新授权的专用浏览器将停用。请在本机配置凭证或验证。</p></div>`;
      $('replaceWarning').hidden=!replace;
      plan.rows.sort((a,b)=>Number(!!b.note)-Number(!!a.note));
      rows.innerHTML=plan.rows.map(r=>`<div class="transferrow">
        <span><b>${esc(r.name)}</b><small>${esc(channels[r.kind])} · ${esc(r.address)}</small>
        ${r.note?'<small class="reason">'+esc(r.note)+'</small>':''}</span>
        ${label(r.skipped||!r.enabled?'disabled':'ok',r.skipped?'跳过':r.enabled?'启用':'停用')}</div>`).join('');
      ready();
    }catch(e){if(current()){preview.replaceChildren();error(e.message);}}
  }
  fileInput.onchange=mode.onchange=inspect;confirm.onchange=ready;inspect();
  $('editor').onsubmit=async e=>{
    e.preventDefault();
    if(apply.disabled||submitting)return;
    fileInput.disabled=mode.disabled=apply.disabled=confirm.disabled=true;
    await change('import_config',{text,mode:mode.value,confirm_replace:confirm.checked,running:data.running},
      '已导入 '+plan.imported+' 个信源，跳过 '+plan.skipped+' 个');
    fileInput.disabled=mode.disabled=confirm.disabled=false;ready();
  };
};

refresh();
setInterval(()=>{if(!$dlg.open&&!submitting&&!document.hidden)refresh();},5000);
