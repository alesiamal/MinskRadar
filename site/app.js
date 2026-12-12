const $=s=>document.querySelector(s), tabs=[...document.querySelectorAll('nav button')];
const [query,category,venue,cost]=$('form').elements;
const local=new Date(Date.now()+10800000), today=local.toISOString().slice(0,10);
const date=d=>new Date(d+'T00:00Z'), iso=d=>d.toISOString().slice(0,10);
function shift(d,n){let t=date(d);t.setUTCDate(t.getUTCDate()+n);return iso(t)}
const fmt=(d,opts)=>date(d).toLocaleDateString('ru-RU',{...opts,timeZone:'UTC'});
let events=[],mode=0,month=today.slice(0,7)+'-01',day='',favorites=false;
let saved=new Set(JSON.parse(localStorage.getItem('radar.fav')||'[]'));
function el(parent,tag,text,cls=''){
 const e=document.createElement(tag);e.className=cls;e.textContent=text;parent.append(e);return e
}
const past=e=>(e.end||e.start.slice(0,10)+'T23:59')<local.toISOString().slice(0,16);
const covers=(e,d)=>e.start.slice(0,10)<=d&&(e.end||e.start).slice(0,10)>=d;
function ics(e){
 const stamp=t=>new Date(t+':00+03:00').toISOString().replaceAll(/[-:]|\.\d{3}/g,'');
 const escape=s=>s.replaceAll(/([\\,;])/g,'\\$1').replaceAll(/\r?\n/g,'\\n');
 let lines=['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//Minsk Radar//RU','BEGIN:VEVENT','UID:'+escape(e.id)+'@minsk-radar','DTSTAMP:'+new Date().toISOString().replaceAll(/[-:]|\.\d{3}/g,''),'DTSTART:'+stamp(e.start)];
 if(e.end)lines.push('DTEND:'+stamp(e.end));
 lines.push('SUMMARY:'+escape(e.title),'LOCATION:'+escape([e.venue,e.address].filter(Boolean).join(', ')),'END:VEVENT','END:VCALENDAR','');
 return 'data:text/calendar;charset=utf-8,'+encodeURIComponent(lines.join('\r\n'))
}
function card(e){
 const a=el($('#list'),'article',''), poster=el(a,'div','','poster'),d=e.start.slice(0,10);
 el(poster,'b',d.slice(8)+'.'+d.slice(5,7));el(poster,'span',e.start.slice(11)+(e.end?' → '+e.end.slice(11):''));
 const c=el(a,'div','','card'),top=el(c,'div','','row');
 el(top,'em',e.category);el(top,'em',e.price==null?'Цена неизвестна':e.price?e.price+' BYN':'Бесплатно');
 if(e.status!=='Анонсировано'||past(e))el(top,'em',e.status==='Анонсировано'?'Прошло':e.status);
 let heart=el(top,'button',saved.has(e.id)?'♥':'♡','heart');
 heart.setAttribute('aria-label','В избранное · '+e.title);heart.setAttribute('aria-pressed',saved.has(e.id));
 heart.onclick=()=>{saved.has(e.id)?saved.delete(e.id):saved.add(e.id);localStorage.setItem('radar.fav',JSON.stringify([...saved]));render()};
 el(c,'h3',e.title);el(c,'div',[e.venue,e.address].filter(Boolean).join(' · '));
 if(e.description)el(c,'p',e.description);
 let more=el(c,'details','');el(more,'summary','Дата и программа');
 el(more,'p',e.start.replace('T',' ')+(e.end?' — '+e.end.replace('T',' '):''));
 for(const artist of e.lineup||[])el(more,'p',artist);
 const actions=el(c,'div','','row actions');
 if(e.status!=='Отменено'){let link=el(actions,'a','+ В календарь');link.download=e.id+'.ics';link.href=ics(e)}
 el(actions,'a','@'+e.source).href='https://www.instagram.com/'+encodeURIComponent(e.source)+'/';
}
function render(){
 tabs.forEach((b,i)=>b.classList.toggle('on',i===mode));$('#fav').setAttribute('aria-pressed',favorites);
 $('#calendar').hidden=mode!==5;
 const sat=shift(today,(6-date(today).getUTCDay()+7)%7-(date(today).getUTCDay()===0?7:0));
 let rows=events.filter(e=>(!favorites||saved.has(e.id))&&(!category.value||e.category===category.value)&&(!venue.value||venue.value===e.venue)&&(!cost.value||(e.price!=null&&e.price<=Number(cost.value)))&&[e.title,e.venue,e.address,e.description,e.category,...e.lineup||[]].join(' ').toLowerCase().includes(query.value.trim().toLowerCase()));
 if(mode===5){
 const g=$('#grid');g.replaceChildren();$('#label').textContent=fmt(month,{month:'long',year:'numeric'});
 for(const w of 'Пн Вт Ср Чт Пт Сб Вс'.split(' '))el(g,'span',w);
 for(let i=0;i<(date(month).getUTCDay()+6)%7;i++)el(g,'span','');
 for(let d=month;d.slice(0,7)===month.slice(0,7);d=shift(d,1)){
 let b=el(g,'button',Number(d.slice(8)),rows.some(e=>covers(e,d))?'has':'');b.classList.toggle('on',day===d);b.onclick=()=>{day=day===d?'':d;render()}
 }}
 rows=rows.filter(e=>[!past(e),covers(e,today),covers(e,shift(today,1)),covers(e,sat)||covers(e,shift(sat,1)),past(e),day?covers(e,day):e.start.slice(0,7)<=month.slice(0,7)&&(e.end||e.start)>=month][mode]);
 rows.sort((a,b)=>a.start.localeCompare(b.start)*(mode===4?-1:1));
 $('#heading').textContent=(favorites?'Избранное':mode===0?'Ближайшие события':tabs[mode].textContent)+' · '+rows.length;
 $('#list').replaceChildren();rows.forEach(card);
 if(!rows.length){let box=el($('#list'),'div','По этим условиям событий нет. ','empty');if(mode!==4&&events.some(past))el(box,'button','Открыть архив').onclick=()=>reset(4)}
}
function reset(i=0){$('form').reset();favorites=false;mode=i;month=today.slice(0,7)+'-01';day='';render()}
tabs.forEach((b,i)=>b.onclick=()=>{mode=i;day='';render()});
$('#reset').onclick=()=>reset();$('#fav').onclick=()=>{favorites=!favorites;render()};
$('form').oninput=render;
for(let [id,n] of [['#prev',-1],['#next',1]])$(id).onclick=()=>{let t=date(month);t.setUTCMonth(t.getUTCMonth()+n);month=iso(t);day='';render()};
fetch('./events.json').then(r=>r.json()).then(data=>{
 events=data;for(let [field,key] of [[category,'category'],[venue,'venue']])for(let value of new Set(events.map(e=>e[key])))field.add(new Option(value,value));render()
}).catch(()=>$('#list').textContent='Не удалось открыть афишу. Обнови страницу.');
