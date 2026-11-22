#!/usr/bin/env python3
"""China supplier orders: the markup both pages share, and her whole page.

Two surfaces draw the same sheet: the staff page (china.py, behind the Labs
login) and the supplier's own page (/cn/<token>, no login). The table, the
photo viewer and their styles live here once so the sheet she reads and the
sheet staff check are the same thing, not two things that drifted.

Stdlib only and free of side effects: agent_chat_server runs on the system
Python and imports this through china_http.
"""

# Class names are all "cn-" prefixed. The staff page also loads HUB_STYLE, and
# an unprefixed .chip or .tabs here would silently restyle the shared header.
SHEET_CSS = r"""
.cn-btn{min-height:44px;border-radius:10px;border:1px solid var(--border-2);background:var(--card);
  color:var(--ink);font:inherit;font-weight:650;padding:8px 16px;cursor:pointer;text-decoration:none;
  display:inline-flex;align-items:center;justify-content:center;gap:6px}
.cn-btn.primary{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.cn-btn.danger{color:var(--bad)}
.cn-btn[disabled]{opacity:.45;cursor:not-allowed}
.cn-mini{min-height:32px;font:inherit;font-size:12px;font-weight:650;border-radius:7px;border:1px solid var(--border-2);
  background:var(--card);color:var(--body);padding:4px 9px;cursor:pointer;display:inline-flex;align-items:center;position:relative}
.cn-file{position:relative;overflow:hidden}
.cn-file input{position:absolute;inset:0;opacity:0;cursor:pointer;font-size:0}
.cn-chip{display:inline-flex;align-items:center;border-radius:999px;padding:3px 9px;font-size:12px;font-weight:650;white-space:nowrap}
.cn-chip.ok{background:var(--good-bg);color:var(--good)}
.cn-chip.bad{background:var(--bad-bg);color:var(--bad)}
.cn-chip.gold{background:var(--accent-bg);color:var(--accent-ink)}
.cn-chip.neutral{background:var(--card-2);color:var(--muted);border:1px solid var(--border)}
.cn-banner{border:1px dashed var(--border-2);border-radius:8px;padding:9px 12px;font-size:13px;color:var(--muted);background:var(--card-2)}
.cn-banner.warn{border-style:solid;border-color:var(--bad);color:var(--bad);background:var(--bad-bg)}
.cn-not{display:inline-block;background:var(--bad-bg);color:var(--bad);font-weight:750;border-radius:5px;padding:0 6px;letter-spacing:.02em}
.cn-missing{display:inline-block;background:var(--bad);color:#fff;font-weight:750;border-radius:5px;padding:0 6px}
.cn-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.cn-row .cn-sp{flex:1}
.cn-saved{font-size:12.5px;color:var(--good);font-weight:650}
.cn-saved.bad{color:var(--bad)}
.cn-wrapbox{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px;display:flex;flex-direction:column;gap:12px;min-width:0}
.cn-shead{display:flex;flex-wrap:wrap;gap:6px 20px;justify-content:space-between;align-items:flex-end}
.cn-shead h2{margin:0;font-size:20px;color:var(--ink);letter-spacing:-.01em}
.cn-meta{font-size:13px;color:var(--muted)}
.cn-scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
table.cn-sheet{border-collapse:collapse;width:100%;min-width:660px;font-size:13.5px}
table.cn-sheet.priced{min-width:800px}
table.cn-sheet.edit{min-width:880px}
table.cn-sheet th,table.cn-sheet td{border:1px solid var(--sheet-rule);padding:9px 10px;vertical-align:middle;text-align:center}
table.cn-sheet th{font-size:11.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);background:var(--card-2);font-weight:650}
table.cn-sheet td.det{text-align:left}
table.cn-sheet tfoot td{font-weight:700;color:var(--ink);background:var(--card-2)}
table.cn-sheet tfoot td.r{text-align:right}
table.cn-sheet tr.x td{background:var(--accent-bg)}
.cn-ph{display:flex;flex-wrap:wrap;gap:6px;justify-content:center;align-items:center}
.cn-ph img{width:96px;height:96px;flex:none;object-fit:cover;border-radius:6px;background:#fff;cursor:zoom-in}
.cn-ph.many img{width:72px;height:72px}
.cn-hp{position:relative;display:inline-flex}
.cn-hp button{position:absolute;top:-6px;right:-6px;width:24px;height:24px;border-radius:50%;border:1px solid var(--border-2);
  background:var(--card);color:var(--bad);font-weight:800;line-height:1;cursor:pointer;padding:0}
.cn-num{font-variant-numeric:tabular-nums}
.cn-bigq{font-size:26px;font-weight:800;color:var(--ink);font-variant-numeric:tabular-nums;line-height:1}
.cn-typ b{display:block;color:var(--ink)}
.cn-typ span{font-family:var(--mono);font-size:11.5px;color:var(--muted)}
dl.cn-det{margin:0;display:grid;grid-template-columns:auto 1fr;gap:3px 10px}
dl.cn-det dt{color:var(--muted);font-size:12.5px}
dl.cn-det dd{margin:0;color:var(--ink);font-weight:600;overflow-wrap:anywhere}
.cn-chg{margin-top:7px;padding:5px 8px;border-radius:6px;background:var(--accent-bg);color:var(--accent-ink);font-size:12.5px;font-weight:600}
.cn-note{margin-top:6px;font-size:12.5px;color:var(--body);overflow-wrap:anywhere}
.cn-hernote{margin-top:7px;padding:5px 8px;border-radius:6px;background:var(--good-bg);color:var(--good);font-size:12.5px;font-weight:600;overflow-wrap:anywhere}
.cn-was{display:block;margin-top:4px;font-size:11.5px;color:var(--accent-ink);font-weight:650}
.cn-txt{width:100%;min-height:40px;border-radius:9px;border:1px solid var(--border-2);background:var(--card);color:var(--ink);font:inherit;padding:6px 11px}
.cn-cell{width:84px;min-height:40px;text-align:right;border-radius:8px;border:1px solid var(--border-2);background:var(--card);color:var(--ink);
  font:inherit;padding:6px 9px;font-variant-numeric:tabular-nums}
.cn-cell.q{width:64px;text-align:center;font-size:20px;font-weight:800}
.cn-hnote{margin-top:8px}
#cn-lb{position:fixed;inset:0;z-index:300;background:rgba(12,12,13,.92);display:flex;align-items:center;justify-content:center;gap:10px;
  padding:max(16px,env(safe-area-inset-top,0px)) 12px max(16px,env(safe-area-inset-bottom,0px))}
#cn-lb[hidden]{display:none}
#cn-lb img{max-width:min(100%,900px);max-height:86vh;min-width:0;border-radius:10px;background:#fff;object-fit:contain}
#cn-lb button{border:1px solid rgba(255,255,255,.35);background:rgba(255,255,255,.14);color:#fff;border-radius:10px;min-width:44px;
  min-height:44px;font-size:22px;font-weight:600;flex:none;cursor:pointer}
#cn-lb #cn-lbx{position:absolute;top:calc(12px + env(safe-area-inset-top,0px));right:12px;font-size:14px;padding:0 14px}
#cn-lbc{position:absolute;bottom:calc(14px + env(safe-area-inset-bottom,0px));left:0;right:0;text-align:center;color:#fff;font-size:13px}
#cn-toast{position:fixed;left:50%;bottom:calc(20px + env(safe-area-inset-bottom,0px));transform:translateX(-50%) translateY(20px);
  background:var(--ink);color:var(--bg);padding:10px 16px;border-radius:10px;font-weight:600;font-size:13.5px;opacity:0;pointer-events:none;
  transition:opacity .2s,transform .2s;max-width:calc(100vw - 32px);text-align:center;z-index:310}
#cn-toast.on{opacity:1;transform:translateX(-50%)}
@media (prefers-reduced-motion: reduce){#cn-toast{transition:none}}
"""

# cnSheet draws one order as the table. Everything typed by a person, ours or
# hers, goes through esc(): her notes and row text are untrusted input shown
# on a signed-in staff page.
SHEET_JS = r"""
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function $(id){return document.getElementById(id);}
var cnToastT;
function cnToast(t){var e=$('cn-toast');if(!e)return;e.textContent=t;e.classList.add('on');clearTimeout(cnToastT);cnToastT=setTimeout(function(){e.classList.remove('on');},2800);}
function cnRows(rows){
  return '<dl class="cn-det">'+rows.map(function(r){
    var v=r[2]==='not'?'<span class="cn-not">NOT INCLUDED</span>':(r[2]==='missing'?'<span class="cn-missing">'+esc(r[1])+'</span>':esc(r[1]));
    return '<dt>'+esc(r[0])+'</dt><dd>'+v+'</dd>';}).join('')+'</dl>';
}
function cnImgs(code,names){
  return names.map(function(n){return '<img src="'+CN_PHOTO(code,n)+'" alt="Photo" data-z tabindex="0" loading="lazy">';}).join('');
}
function cnMarks(l){
  var out='';
  if(l.note) out+='<div class="cn-note">Note: '+esc(l.note)+'</div>';
  if(l.change) out+='<div class="cn-chg">Changed in version '+esc(l.change.v)+'. '+esc(l.change.d.join('; '))+'</div>';
  else if(l.added>1) out+='<div class="cn-chg">New in version '+esc(l.added)+'.</div>';
  return out;
}
/* o.edit: her own working copy with inputs. o.rows: her rows as she is typing them. */
function cnSheet(m,o){
  o=o||{};
  var her=m.view==='her', edit=!!o.edit&&m.editable, code=m.code;
  var body=m.lines.map(function(l){
    var hp=her?(l.her_photos||[]):[], n=l.photos.length+hp.length, id=l.id;
    var mine=hp.map(function(p){
      var img='<img src="'+CN_PHOTO(code,p)+'" alt="Photo from supplier" data-z tabindex="0" loading="lazy">';
      return edit?'<span class="cn-hp">'+img+'<button type="button" data-hdel="'+esc(p)+'" aria-label="Remove this photo">&times;</button></span>':img;
    }).join('');
    var h='<tr><td><div class="cn-typ"><b>'+esc(l.type)+'</b><span>'+esc(l.ref)+'</span></div></td><td class="cn-num">'+l.no+'</td>'+
      '<td><div class="cn-ph'+(n>1?' many':'')+'">'+cnImgs(code,l.photos)+mine+'</div>'+
      (edit?'<span class="cn-mini cn-file" style="margin-top:6px">Add photo<input type="file" accept="image/*" multiple data-lp="'+id+'" aria-label="Add photo to line '+l.no+'"></span>':'')+'</td>'+
      '<td>'+esc(l.size)+'</td><td class="det">'+cnRows(l.rows)+cnMarks(l);
    if(her){
      if(edit) h+='<input class="cn-txt cn-hnote" data-h="note" data-i="'+id+'" value="'+esc(l.her_note)+'" maxlength="300" placeholder="Your note for this line" aria-label="Your note for line '+l.no+'">';
      else if(l.her_note) h+='<div class="cn-hernote">Supplier note: '+esc(l.her_note)+'</div>';
    }
    h+='</td><td>';
    if(her&&edit) h+='<input class="cn-cell q" data-h="qty" data-i="'+id+'" data-o="'+l.qty+'" inputmode="numeric" value="'+esc(l.her_qty)+'" aria-label="Quantity for line '+l.no+'"><small class="cn-was" data-was="'+id+'"'+(l.her_qty===l.qty?' hidden':'')+'>ordered '+l.qty+'</small>';
    else if(her) h+='<span class="cn-bigq">'+esc(l.her_qty)+'</span>'+(l.her_qty!==l.qty?'<small class="cn-was">ordered '+l.qty+'</small>':'');
    else h+='<span class="cn-bigq">'+l.qty+'</span>';
    h+='</td>';
    if(her){
      h+='<td class="cn-num">'+(edit?'<input class="cn-cell" data-h="price" data-i="'+id+'" inputmode="decimal" value="'+esc(l.price)+'" placeholder="0.00" aria-label="Unit price for line '+l.no+'">':esc(l.price))+'</td>'+
         '<td class="cn-num" data-rt="'+id+'">'+esc(l.total)+'</td>';
    }
    return h+'</tr>';
  }).join('');
  var extra='';
  if(her&&edit){
    extra=(o.rows||[]).map(function(r,j){
      var no=m.lines.length+j+1;
      return '<tr class="x"><td><input class="cn-txt" data-h="xtype" data-i="'+j+'" value="'+esc(r.type)+'" maxlength="60" placeholder="Type" aria-label="Type for row '+no+'"></td>'+
        '<td class="cn-num">'+no+'</td><td><button type="button" class="cn-mini" data-xdel="'+j+'">Remove row</button></td><td></td>'+
        '<td class="det"><input class="cn-txt" data-h="xdet" data-i="'+j+'" value="'+esc(r.details)+'" maxlength="200" placeholder="Details" aria-label="Details for row '+no+'"></td>'+
        '<td><input class="cn-cell q" data-h="xqty" data-i="'+j+'" inputmode="numeric" value="'+esc(r.qty==null?'':r.qty)+'" aria-label="Quantity for row '+no+'"></td>'+
        '<td class="cn-num"><input class="cn-cell" data-h="xprice" data-i="'+j+'" inputmode="decimal" value="'+esc(r.price)+'" placeholder="0.00" aria-label="Unit price for row '+no+'"></td>'+
        '<td class="cn-num" data-xt="'+j+'"></td></tr>';
    }).join('');
  } else if(her){
    extra=m.extra.map(function(r){
      return '<tr class="x"><td><div class="cn-typ"><b>'+esc(r.type)+'</b><span>added by supplier</span></div></td><td class="cn-num">'+r.no+'</td><td></td><td></td>'+
        '<td class="det">'+esc(r.details)+'</td><td>'+(r.qty?'<span class="cn-bigq">'+esc(r.qty)+'</span>':'')+'</td>'+
        '<td class="cn-num">'+esc(r.price)+'</td><td class="cn-num">'+esc(r.total)+'</td></tr>';
    }).join('');
  }
  return '<div class="cn-scroll"><table class="cn-sheet'+(her?' priced':'')+(edit?' edit':'')+'"><thead><tr><th>Type</th><th>No.</th><th>Photo</th><th>Size</th><th>Details</th><th>Qty</th>'+
    (her?'<th>Unit price $</th><th>Total $</th>':'')+'</tr></thead><tbody>'+body+extra+'</tbody><tfoot><tr><td colspan="5" class="r">Total pieces</td>'+
    '<td class="cn-num" data-pcs>'+(her?m.her_pieces:m.pieces)+'</td>'+(her?'<td class="r">Product cost</td><td class="cn-num" data-sum>'+esc(m.cost)+'</td>':'')+'</tr></tfoot></table></div>';
}
/* photos open large; arrows step through the photos of the same line */
var cnZ={list:[],i:0};
function cnZshow(){$('cn-lbi').src=cnZ.list[cnZ.i];var many=cnZ.list.length>1;$('cn-lbp').hidden=!many;$('cn-lbn').hidden=!many;$('cn-lbc').textContent=many?(cnZ.i+1)+' of '+cnZ.list.length:'';}
function cnZoom(img){
  var box=img.closest('.cn-ph,.cn-thumbs')||img.parentNode;
  cnZ.list=Array.prototype.map.call(box.querySelectorAll('img[data-z]'),function(x){return x.src;});
  cnZ.i=Math.max(0,cnZ.list.indexOf(img.src));cnZshow();$('cn-lb').hidden=false;$('cn-lbx').focus();
}
function cnZstep(d){cnZ.i=(cnZ.i+d+cnZ.list.length)%cnZ.list.length;cnZshow();}
function cnChrome(){
  var d=document.createElement('div');
  d.innerHTML='<div id="cn-lb" hidden role="dialog" aria-modal="true" aria-label="Photo"><button type="button" id="cn-lbx">Close</button>'+
    '<button type="button" id="cn-lbp" aria-label="Previous photo">&lsaquo;</button><img id="cn-lbi" alt="Photo, large">'+
    '<button type="button" id="cn-lbn" aria-label="Next photo">&rsaquo;</button><div id="cn-lbc"></div></div><div id="cn-toast" role="status" aria-live="polite"></div>';
  while(d.firstChild) document.body.appendChild(d.firstChild);
  document.addEventListener('click',function(e){var im=e.target.closest&&e.target.closest('img[data-z]');if(im){e.preventDefault();cnZoom(im);}});
  $('cn-lb').addEventListener('click',function(e){if(e.target.id==='cn-lbp')cnZstep(-1);else if(e.target.id==='cn-lbn')cnZstep(1);else if(e.target.id!=='cn-lbi')$('cn-lb').hidden=true;});
  document.addEventListener('keydown',function(e){
    if(!$('cn-lb').hidden){if(e.key==='Escape')$('cn-lb').hidden=true;else if(e.key==='ArrowLeft')cnZstep(-1);else if(e.key==='ArrowRight')cnZstep(1);}
    else if(e.key==='Enter'&&e.target.matches&&e.target.matches('img[data-z]'))cnZoom(e.target);
  });
}
/* shrink a phone photo before it travels; keeps uploads small on a slow line */
function cnShrink(file){
  return new Promise(function(done){
    var url=URL.createObjectURL(file), img=new Image();
    img.onload=function(){
      var max=1800, s=Math.min(1,max/Math.max(img.width,img.height));
      var c=document.createElement('canvas');c.width=Math.round(img.width*s);c.height=Math.round(img.height*s);
      var g=c.getContext('2d');g.fillStyle='#fff';g.fillRect(0,0,c.width,c.height);g.drawImage(img,0,0,c.width,c.height);
      URL.revokeObjectURL(url);
      c.toBlob(function(b){done(b||file);},'image/jpeg',0.86);
    };
    img.onerror=function(){URL.revokeObjectURL(url);done(file);};
    img.src=url;
  });
}
"""

_PUBLIC_VARS = r"""
:root{--bg:#f8f8f7;--card:#fff;--card-2:#f4f4f2;--border:#e8e7e3;--border-2:#dedcd6;--ink:#191918;--body:#3f3f3c;--muted:#77766f;
  --accent:#996c1f;--accent-ink:#7a5416;--accent-bg:rgba(153,108,31,.09);--on-accent:#fff;--good:#188351;--good-bg:rgba(24,131,81,.10);
  --bad:#c23a2b;--bad-bg:rgba(204,63,47,.09);--sheet-rule:#b9b7b0;
  --sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;--mono:ui-monospace,"SF Mono",Consolas,monospace}
@media (prefers-color-scheme:dark){:root{--bg:#111113;--card:#1a1a1d;--card-2:#212124;--border:#2a2a2e;--border-2:#37373c;--ink:#f2f2f0;
  --body:#c9c9c4;--muted:#96968f;--accent:#d8a94c;--accent-ink:#e5be6e;--accent-bg:rgba(216,169,76,.12);--on-accent:#1a1508;--good:#3fc380;
  --good-bg:rgba(63,195,128,.12);--bad:#ef6b5b;--bad-bg:rgba(239,107,91,.12);--sheet-rule:#4a4a50}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--body);font:14.5px/1.45 var(--sans);
  padding:calc(18px + env(safe-area-inset-top,0px)) max(16px,env(safe-area-inset-right,0px)) calc(48px + env(safe-area-inset-bottom,0px)) max(16px,env(safe-area-inset-left,0px))}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
img{max-width:100%}
[hidden]{display:none!important}
.pg{max-width:980px;margin:0 auto;display:flex;flex-direction:column;gap:16px}
.pg-top{display:flex;gap:10px;align-items:center}
.pg-dot{width:32px;height:32px;border-radius:8px;flex:none;background:var(--accent);color:var(--on-accent);font-weight:800;display:flex;align-items:center;justify-content:center}
.pg-top b{display:block;color:var(--ink);font-size:17px}
.pg-top div span{color:var(--muted);font-size:12.5px}
.pg-h{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center}
.pg-h h2{margin:0;font-size:19px;color:var(--ink)}
.pg-h .cn-meta{flex-basis:100%}
.pg-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px}
.pg-box{border:1px solid var(--border);border-radius:10px;padding:12px;display:flex;flex-direction:column;gap:8px;min-width:0}
.pg-box h3{margin:0;font-size:11.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);font-weight:650}
.pg-box .cn-row{flex-wrap:nowrap}
.pg-box .cn-txt{flex:1;min-width:0}
.cn-thumbs{display:flex;flex-wrap:wrap;gap:8px}
.cn-thumbs img{width:60px;height:60px;object-fit:cover;border-radius:7px;border:1px solid var(--border);cursor:zoom-in}
.pg-help{margin:0;color:var(--muted);font-size:13.5px;max-width:70ch}
details.pg-old>summary{cursor:pointer;list-style:none;display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center}
details.pg-old>summary::-webkit-details-marker{display:none}
details.pg-old>summary b{color:var(--ink);font-size:15px}
details.pg-old[open]>summary{margin-bottom:12px}
"""

# Her page. English kept short and plain on purpose: it is read by someone
# for whom English is a working language, not a first one.
_PUBLIC_JS = r"""
var BASE=location.pathname.replace(/\/+$/,'');
function CN_PHOTO(code,name){return BASE+'/photo/'+encodeURIComponent(code)+'/'+encodeURIComponent(name);}
var ORD={}, ROWS={}, DIRTY={}, TIMER={}, OPEN={}, SEQ={};
var STATUS={sent:['New order','gold'],shipped:['Shipped','ok'],received:['Received by Timelabs','neutral'],cancelled:['Cancelled','bad']};
function call(path,opt){
  return fetch(BASE+path,opt||{}).then(function(r){
    return r.json().catch(function(){return {};}).then(function(d){if(!r.ok) throw new Error(d.error||'Could not reach the server.');return d;});
  });
}
function post(path,data){return call(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});}
function take(m){
  ORD[m.code]=m;
  if(!DIRTY[m.code]) ROWS[m.code]=m.extra.map(function(r){return {type:r.type,details:r.details,qty:r.qty,price:r.price};});
}
function chip(m){
  var s=STATUS[m.status]||['',''];
  if(m.status==='sent'&&m.her_shipped) s=['Shipped, waiting for Timelabs to confirm','ok'];
  return '<span class="cn-chip '+s[1]+'">'+s[0]+'</span>';
}
function orderHtml(m){
  var c=m.code, links=['xlsx','pdf','png'].map(function(x){
    var label={xlsx:'Download Excel',pdf:'Download PDF',png:'Download image'}[x];
    return '<a class="cn-btn" href="'+BASE+'/export/'+c+'.'+x+'" data-dl>'+label+'</a>';}).join('');
  var head='<div class="pg-h"><h2>Order '+c+'</h2>'+chip(m)+'<span class="cn-meta">Version '+m.version+' &middot; '+esc(m.date)+' &middot; '+m.lines.length+' lines &middot; '+m.pieces+' pieces ordered</span></div>';
  var note='';
  if(m.status==='cancelled') note='<div class="cn-banner warn">Timelabs cancelled this order. Please do not make it.</div>';
  else if(m.version>1) note='<div class="cn-banner">This is version '+m.version+'. Timelabs changed the order. Changed lines are marked in the sheet.</div>';
  var tools='<div class="cn-row">'+links+'<span class="cn-sp"></span><span class="cn-saved" data-saved="'+c+'">'+(m.editable?'All changes saved':'')+'</span></div>';
  var sheet=cnSheet(m,{edit:true,rows:ROWS[c]});
  var more=m.editable?'<div class="cn-row"><button type="button" class="cn-btn" data-addrow="'+c+'">Add a row</button></div>':'';
  var boxes='<div class="pg-grid"><div class="pg-box"><h3>Parcel photos</h3><div class="cn-thumbs">'+m.parcel_photos.map(function(p){
      var img='<img src="'+CN_PHOTO(c,p)+'" alt="Parcel photo" data-z tabindex="0">';
      return m.editable?'<span class="cn-hp">'+img+'<button type="button" data-hdel="'+esc(p)+'" aria-label="Remove this photo">&times;</button></span>':img;}).join('')+'</div>'+
      (m.editable?'<span class="cn-btn cn-file">Add photos<input type="file" accept="image/*" multiple data-lp="0" aria-label="Add parcel photos"></span>':'')+'</div>'+
    '<div class="pg-box"><h3>Shipping</h3>'+(m.editable
      ?'<div class="cn-row"><input class="cn-txt" data-track="'+c+'" maxlength="80" placeholder="Tracking number" aria-label="Tracking number" value="'+esc(m.tracking)+'"><button type="button" class="cn-btn" data-ship="'+c+'">'+(m.her_shipped?'Update':'Mark shipped')+'</button></div>'+
        (m.her_shipped?'<span class="cn-meta">You marked this shipped on '+esc(m.her_shipped)+'.</span>':'')
      :'<span class="cn-meta">'+(m.tracking?'Tracking: '+esc(m.tracking):'No tracking number.')+'</span>')+'</div></div>';
  return '<div data-order="'+c+'" style="display:flex;flex-direction:column;gap:12px">'+head+note+tools+sheet+more+boxes+'</div>';
}
function render(){
  var codes=Object.keys(ORD).sort().reverse();
  if(!codes.length){$('orders').innerHTML='<div class="cn-wrapbox"><p class="pg-help">No orders yet. New orders from Timelabs will show here.</p></div>';return;}
  var live=codes.filter(function(c){return ORD[c].editable;}), rest=codes.filter(function(c){return !ORD[c].editable;});
  var html=live.map(function(c){return '<section class="cn-wrapbox">'+orderHtml(ORD[c])+'</section>';}).join('');
  html+=rest.map(function(c){var m=ORD[c];
    return '<details class="cn-wrapbox pg-old" data-old="'+c+'"'+(OPEN[c]?' open':'')+'><summary><b>Order '+c+'</b>'+chip(m)+'<span class="cn-meta">'+esc(m.date)+' &middot; '+m.lines.length+' lines &middot; '+m.pieces+' pieces &middot; open to see the sheet</span></summary>'+orderHtml(m)+'</details>';}).join('');
  $('orders').innerHTML=html;
  codes.forEach(totals);
}
function num(s){var n=parseFloat(s);return isFinite(n)&&n>0?n:0;}
function totals(c){
  var box=document.querySelector('[data-order="'+c+'"]'), m=ORD[c]; if(!box||!m.editable) return;
  var sum=0, pcs=0, any=false;
  m.lines.forEach(function(l){
    var q=box.querySelector('[data-h="qty"][data-i="'+l.id+'"]'), p=box.querySelector('[data-h="price"][data-i="'+l.id+'"]');
    var qty=q.value===''?l.qty:parseInt(q.value,10)||0, price=num(p.value);
    pcs+=qty; if(price){any=true;sum+=price*qty;}
    box.querySelector('[data-rt="'+l.id+'"]').textContent=price?(price*qty).toFixed(2):'';
    box.querySelector('[data-was="'+l.id+'"]').hidden=qty===l.qty;
  });
  (ROWS[c]||[]).forEach(function(r,j){
    var price=num(r.price), qty=parseInt(r.qty,10)||0, cell=box.querySelector('[data-xt="'+j+'"]');
    pcs+=qty; if(price){any=true;sum+=price*(qty||1);}
    if(cell) cell.textContent=price?(price*(qty||1)).toFixed(2):'';
  });
  box.querySelector('[data-pcs]').textContent=pcs;
  box.querySelector('[data-sum]').textContent=any?sum.toFixed(2):'';
}
function mark(c,text,bad){var e=document.querySelector('[data-saved="'+c+'"]');if(e){e.textContent=text;e.classList.toggle('bad',!!bad);}}
function collect(c){
  var box=document.querySelector('[data-order="'+c+'"]'), lines={};
  ORD[c].lines.forEach(function(l){
    var g=function(k){return box.querySelector('[data-h="'+k+'"][data-i="'+l.id+'"]').value;};
    lines[l.id]={price:g('price'),qty:g('qty')===''?null:g('qty'),note:g('note')};
  });
  return {lines:lines,rows:ROWS[c]};
}
function save(c){
  clearTimeout(TIMER[c]); mark(c,'Saving…');
  var seq=SEQ[c];
  return post('/save',{code:c,her:collect(c)}).then(function(d){
    if(SEQ[c]!==seq) return;            /* she typed again while this was in flight */
    DIRTY[c]=false; ORD[c]=d.order; mark(c,'All changes saved');
  }).catch(function(e){mark(c,'Not saved. '+e.message,true);});
}
function touch(c){DIRTY[c]=true;SEQ[c]=(SEQ[c]||0)+1;mark(c,'Saving…');clearTimeout(TIMER[c]);TIMER[c]=setTimeout(function(){save(c);},900);totals(c);}
function codeOf(el){var b=el.closest('[data-order]');return b?b.getAttribute('data-order'):null;}
document.addEventListener('input',function(e){
  var el=e.target, k=el.dataset?el.dataset.h:null, c=k?codeOf(el):null; if(!c) return;
  if(k==='price'||k==='xprice') el.value=el.value.replace(/[^0-9.]/g,'');
  if(k==='qty'||k==='xqty') el.value=el.value.replace(/\D/g,'');
  if(k.charAt(0)==='x'){var r=ROWS[c][+el.dataset.i]; r[{xtype:'type',xdet:'details',xqty:'qty',xprice:'price'}[k]]=el.value;}
  touch(c);
});
document.addEventListener('change',function(e){
  var el=e.target; if(el.type!=='file'||el.dataset.lp===undefined) return;
  var c=codeOf(el), files=Array.prototype.slice.call(el.files||[]), line=el.dataset.lp; if(!c||!files.length) return;
  cnToast('Adding photo…');
  var chain=DIRTY[c]?post('/save',{code:c,her:collect(c)}).then(function(){DIRTY[c]=false;}):Promise.resolve();
  files.forEach(function(f){
    chain=chain.then(function(){return cnShrink(f);}).then(function(blob){
      return call('/photo?code='+encodeURIComponent(c)+'&line='+encodeURIComponent(line),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:blob});
    }).then(function(d){take(d.order);});
  });
  chain.then(function(){render();cnToast(files.length>1?'Photos added.':'Photo added.');}).catch(function(err){render();cnToast(err.message);});
});
document.addEventListener('click',function(e){
  var t=e.target, c;
  if(t.dataset&&t.dataset.addrow){c=t.dataset.addrow;var keep=collect(c);ROWS[c].push({type:'',details:'',qty:null,price:''});keep.rows=ROWS[c];rerender(c,keep);
    var f=document.querySelector('[data-order="'+c+'"] [data-h="xtype"][data-i="'+(ROWS[c].length-1)+'"]');if(f)f.focus();return;}
  if(t.dataset&&t.dataset.xdel!==undefined){c=codeOf(t);var k2=collect(c);ROWS[c].splice(+t.dataset.xdel,1);k2.rows=ROWS[c];rerender(c,k2);touch(c);return;}
  if(t.dataset&&t.dataset.hdel){c=codeOf(t);
    post('/photo/remove',{code:c,name:t.dataset.hdel}).then(function(d){var k3=collect(c);take(d.order);rerender(c,k3);cnToast('Photo removed.');}).catch(function(err){cnToast(err.message);});return;}
  if(t.dataset&&t.dataset.ship){c=t.dataset.ship;var inp=document.querySelector('[data-track="'+c+'"]');
    if(!inp.value.trim()){cnToast('Type the tracking number first.');inp.focus();return;}
    post('/shipped',{code:c,tracking:inp.value}).then(function(d){var k4=collect(c);take(d.order);rerender(c,k4);cnToast('Marked as shipped. Timelabs can see it.');}).catch(function(err){cnToast(err.message);});return;}
  if(t.closest&&t.closest('[data-dl]')&&DIRTY[codeOf(t)]){e.preventDefault();cnToast('Saving your changes first. Tap download again in a moment.');save(codeOf(t));}
});
/* redraw one order but keep what she has typed and not yet saved */
function rerender(c,keep){
  var m=ORD[c];
  m.lines.forEach(function(l){var k=keep.lines[l.id];if(k){l.price=k.price;l.her_qty=k.qty===null?l.qty:(parseInt(k.qty,10)||0);l.her_note=k.note;}});
  render();
}
document.addEventListener('toggle',function(e){var d=e.target;if(d.dataset&&d.dataset.old)OPEN[d.dataset.old]=d.open;},true);
function load(first){
  call('/data').then(function(d){
    $('who').textContent=d.supplier?'Private page for '+d.supplier+'. No sign-in needed. Keep this link to yourself.':'';
    var busy=Object.keys(DIRTY).some(function(c){return DIRTY[c];});
    if(busy&&!first) return;
    var before=JSON.stringify(Object.keys(ORD).map(function(c){return [c,ORD[c].version,ORD[c].status];}));
    ORD={}; d.orders.forEach(take);
    var after=JSON.stringify(Object.keys(ORD).map(function(c){return [c,ORD[c].version,ORD[c].status];}));
    if(first||before!==after){render();if(!first)cnToast('Timelabs updated your orders.');}
  }).catch(function(e){if(first)$('orders').innerHTML='<div class="cn-banner warn">'+esc(e.message)+' Reload the page to try again.</div>';});
}
cnChrome(); load(true);
document.addEventListener('visibilitychange',function(){if(!document.hidden)load(false);});
window.addEventListener('beforeunload',function(e){if(Object.keys(DIRTY).some(function(c){return DIRTY[c];})){e.preventDefault();e.returnValue='';}});
"""


def public_page():
    """Her page. The same document for every valid link; the data comes from
    the token's own JSON endpoint, so nothing about any order is in the HTML."""
    return ("""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><meta name="robots" content="noindex,nofollow">
<title>Orders from Timelabs Co</title><style>""" + _PUBLIC_VARS + SHEET_CSS + """</style></head><body>
<div class="pg">
  <div class="pg-top"><span class="pg-dot">T</span><div><b>Orders from Timelabs Co</b><span id="who"></span></div></div>
  <p class="pg-help">Each order is one sheet. Type in any white box: your unit price, the quantity you can supply,
  a note, or a row of your own. Everything saves by itself. You can download the sheet at any time. Tap a photo to see it large.
  Parts marked <span class="cn-not">NOT INCLUDED</span> must be left out.</p>
  <div id="orders" style="display:flex;flex-direction:column;gap:16px"><div class="cn-wrapbox"><p class="pg-help">Loading your orders…</p></div></div>
</div>
<script>""" + SHEET_JS + _PUBLIC_JS + """</script></body></html>""")


def closed_page():
    """Unknown, reset and mistyped links all get this one page."""
    return ("""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<meta name="color-scheme" content="light dark"><title>Link not active</title><style>""" + _PUBLIC_VARS + """</style></head>
<body><div class="pg"><div class="pg-top"><span class="pg-dot">T</span><div><b>This link is not active</b>
<span>Please ask Timelabs Co for the current link.</span></div></div></div></body></html>""")
