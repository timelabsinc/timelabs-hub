#!/usr/bin/env python3
"""China orders — renders /var/www/ops/china.html.

The staff side of the China supplier tool: build an order for her from fixed
choices, send it, and read back what she typed on her own page. The rules are
all in china_lib and enforced by the server; this page never decides whether
a line is complete or what a sheet says. Every click posts the change and
redraws from the server's answer, so what staff see is what would be sent.

Open to anyone with the Orders tool. Her prices are supplier cost, so the
server blanks them for accounts that are not admins.
"""
import json
import os
import sys

sys.path.insert(0, "/root/ops-dashboard")
import china_lib
from china_pages import SHEET_CSS, SHEET_JS
from hub_shell import HUB_STYLE, WHOAMI_JS, hub_footer, hub_header

OUT = "/var/www/ops/china.html"

CSS = r"""
:root{--on-accent:var(--bg);--sheet-rule:color-mix(in srgb,var(--muted) 55%,var(--border))}
.cn-page{display:flex;flex-direction:column;gap:14px;max-width:1040px}
.cn-back{font-size:13.5px;color:var(--muted);text-decoration:none;font-weight:600;margin-top:10px;display:inline-block}
.cn-tabs{display:flex;gap:4px;background:var(--card-2);border:1px solid var(--border);border-radius:10px;padding:4px}
.cn-tabs button{flex:1;min-height:40px;border:0;background:transparent;border-radius:7px;color:var(--muted);font:inherit;font-weight:600;font-size:13.5px;cursor:pointer}
.cn-tabs button[aria-selected="true"]{background:var(--card);color:var(--ink);box-shadow:0 1px 2px rgba(0,0,0,.08)}
.cn-gate{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:14px 16px;display:flex;flex-wrap:wrap;gap:12px 18px;align-items:center}
.cn-gate .m{flex:1 1 260px;min-width:0}
.cn-gate h2{margin:0 0 2px;font-size:17px;color:var(--ink);display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.cn-gate p{margin:0;font-size:13.5px}
.cn-gate p.why{color:var(--bad);font-weight:600}
.cn-gate p.fine{color:var(--good);font-weight:600}
.cn-list{margin:0;padding-left:18px;font-size:13.5px}
.cn-line{background:var(--card);border:1px solid var(--border);border-radius:12px;overflow:hidden}
.cn-line.bad{border-color:var(--bad)}
.cn-lhead{width:100%;display:grid;grid-template-columns:auto auto minmax(0,1fr) auto;gap:10px 12px;align-items:center;background:transparent;border:0;text-align:left;padding:10px 12px;font:inherit;color:inherit;cursor:pointer}
.cn-lno{width:26px;height:26px;border-radius:50%;background:var(--card-2);border:1px solid var(--border);color:var(--ink);font-weight:700;font-size:13px;display:flex;align-items:center;justify-content:center}
.cn-lph{display:flex;gap:4px}
.cn-lph img{width:52px;height:52px;object-fit:cover;border-radius:7px;border:1px solid var(--border);background:#fff;cursor:zoom-in}
.cn-lph .none{width:52px;height:52px;border-radius:7px;border:1px dashed var(--bad);color:var(--bad);font-size:10.5px;font-weight:700;display:flex;align-items:center;justify-content:center;text-align:center}
.cn-lmain{min-width:0}
.cn-lmain b{display:block;color:var(--ink);font-size:14.5px;overflow-wrap:anywhere}
.cn-lmain span{display:block;color:var(--muted);font-size:12.5px}
.cn-lmain .ref{font-family:var(--mono);font-size:11.5px}
.cn-lend{display:flex;flex-direction:column;align-items:flex-end;gap:4px}
.cn-lqty{font-size:18px;font-weight:750;color:var(--ink);font-variant-numeric:tabular-nums}
.cn-lbody{border-top:1px solid var(--border);padding:12px;display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:14px 18px;background:var(--bg)}
.cn-fld{min-width:0}
.cn-fld>.lab{display:block;font-size:11.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);font-weight:650;margin-bottom:6px}
.cn-fld.miss>.lab{color:var(--bad)}
.cn-fld.miss .cn-txt{border-color:var(--bad)}
.cn-fld .hint{color:var(--bad);font-size:12.5px;margin-top:5px;font-weight:600}
.cn-fld .lock{font-size:12px;color:var(--muted);margin-top:5px}
.cn-fld.wide{grid-column:1/-1}
.cn-fld.auto>.lab{color:var(--accent-ink)}
.cn-fld.auto .cn-opt[aria-pressed="true"]{border-style:dashed}
.cn-fld.auto .cn-txt{border-color:var(--accent);border-style:dashed}
.cn-src{font:inherit;font-size:11px;font-weight:650;letter-spacing:0;text-transform:none;margin-left:6px;padding:2px 8px;border-radius:999px;
  border:1px solid var(--accent);background:var(--accent-bg);color:var(--accent-ink);cursor:pointer}
.cn-banner.cn-auto{border-style:solid;border-color:var(--accent);background:var(--accent-bg);color:var(--accent-ink)}
.cn-gate p.check{color:var(--accent-ink);font-weight:600}
.cn-defs{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px 18px}
.cn-opts{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.cn-opt{min-height:38px;padding:6px 12px;border-radius:9px;border:1px solid var(--border-2);background:var(--card);color:var(--body);font:inherit;font-weight:600;font-size:13.5px;cursor:pointer}
.cn-opt[aria-pressed="true"]{background:var(--accent-bg);border-color:var(--accent);color:var(--accent-ink)}
.cn-opt[disabled]{opacity:.5;cursor:not-allowed}
.cn-other{width:130px;min-height:38px}
.cn-step{display:inline-flex;align-items:center;border:1px solid var(--border-2);border-radius:9px;background:var(--card);overflow:hidden}
.cn-step button{width:42px;height:40px;border:0;background:transparent;font-size:19px;font-weight:600;color:var(--ink);cursor:pointer}
.cn-step input{width:60px;height:40px;border:0;background:transparent;text-align:center;font:inherit;font-weight:750;font-size:17px;color:var(--ink)}
.cn-thumbs{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.cn-thumbs img{width:64px;height:64px;object-fit:cover;border-radius:7px;border:1px solid var(--border);cursor:zoom-in}
.cn-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}
.cn-card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:12px;display:grid;grid-template-columns:auto minmax(0,1fr);gap:10px 12px;align-items:center;text-decoration:none;color:inherit}
.cn-card img,.cn-card .ph0{width:60px;height:60px;border-radius:8px;object-fit:cover;background:var(--card-2);border:1px solid var(--border)}
.cn-card b{display:flex;flex-wrap:wrap;gap:6px;align-items:center;color:var(--ink);font-size:15px}
.cn-card span.s{display:block;color:var(--muted);font-size:12.5px}
.cn-card .flag{color:var(--accent-ink);font-size:12.5px;font-weight:650}
.cn-modal{position:fixed;inset:0;z-index:200;background:rgba(12,12,13,.55);display:flex;align-items:flex-end;justify-content:center;padding:16px}
@media(min-width:640px){.cn-modal{align-items:center}}
.cn-modal[hidden]{display:none}
.cn-sheetbox{background:var(--card);border-radius:14px;border:1px solid var(--border);width:min(100%,560px);max-height:86vh;display:flex;flex-direction:column;gap:12px;padding:16px}
.cn-sheetbox h3{margin:0;font-size:16px;color:var(--ink)}
.cn-pick{overflow:auto;display:flex;flex-direction:column;gap:6px}
.cn-pick label{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:10px;align-items:center;padding:9px 10px;border:1px solid var(--border);border-radius:9px;cursor:pointer;font-size:13.5px}
.cn-pick label b{color:var(--ink)}
.cn-pick input{width:18px;height:18px}
.cn-linkbox{display:flex;flex-wrap:wrap;gap:8px;align-items:center;background:var(--card);border:1px solid var(--border);border-radius:12px;padding:12px 14px}
.cn-linkbox code{font-family:var(--mono);font-size:12.5px;color:var(--body);overflow-wrap:anywhere;flex:1 1 260px;min-width:0}
@media(max-width:460px){.cn-lhead{grid-template-columns:auto auto minmax(0,1fr)}.cn-lend{grid-column:1/-1;flex-direction:row;justify-content:space-between;align-items:center}}
"""

JS = r"""
var API='/ops/agent/api/china';
var FIELDS=__FIELDS__;
var LIST=null, CUR=null, TAB='order', OPENL={};
var STAT={draft:['Draft','neutral'],sent:['Sent','ok'],shipped:['Shipped from China','gold'],received:['Received','neutral'],cancelled:['Cancelled','bad']};
function idOf(code){return parseInt(String(code).slice(3),10);}
function CN_PHOTO(code,name){return API+'/photo?order='+idOf(code)+'&name='+encodeURIComponent(name);}
function api(path,opt){
  return fetch(API+path,opt||{}).then(function(r){
    return r.json().catch(function(){return {};}).then(function(d){if(!r.ok) throw new Error(d.error||('Request failed ('+r.status+')'));return d;});
  });
}
function post(path,data){return api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data||{})});}
function chip(status,extra){var s=STAT[status]||[status,'neutral'];return '<span class="cn-chip '+s[1]+'">'+esc(s[0])+(extra?esc(extra):'')+'</span>';}
function active(f,spec){return (f['if']||[]).every(function(c){var have=spec[c[0]]||'';return c[1]==='=='?have===c[2]:have!==c[2];});}
function copy(text,done){
  (navigator.clipboard?navigator.clipboard.writeText(text):Promise.reject()).then(function(){cnToast(done);})
    .catch(function(){window.prompt('Copy this:',text);});
}

/* ---------------- list ---------------- */
function showList(){
  CUR=null;
  api('/list').then(function(d){
    LIST=d;
    var cards=d.orders.map(function(o){
      var flag=o.her_shipped?'She marked it shipped. Confirm it.':(o.unsent?'Changes not sent yet':'');
      return '<a class="cn-card" href="#'+o.code+'">'+(o.thumb?'<img src="'+CN_PHOTO(o.code,o.thumb)+'" alt="">':'<span class="ph0"></span>')+
        '<span><b>'+o.code+' '+chip(o.status,o.version>1?', v'+o.version:'')+'</b><span class="s">'+o.lines+' lines · '+o.pieces+' pieces'+(o.sent?' · sent '+esc(o.sent):' · started '+esc(o.created))+'</span>'+
        (flag?'<span class="flag">'+flag+'</span>':'')+'</span></a>';
    }).join('');
    $('cn-root').innerHTML='<div class="page-head"><h1 class="page-title">China orders</h1><p class="page-sub">Orders for '+esc(d.supplier)+
      '. She sees only what you send: our order number, the details, photos and quantity. Never a customer or a selling price.</p></div>'+
      '<div class="cn-row"><button type="button" class="cn-btn primary" id="cn-new">New China order</button>'+
      '<button type="button" class="cn-btn" id="cn-rename">Rename supplier</button></div>'+
      (d.link?'<div class="cn-linkbox"><span class="cn-meta">Her private page</span><code>'+esc(d.link)+'</code>'+
      '<button type="button" class="cn-btn" id="cn-copylink">Copy link</button><button type="button" class="cn-btn danger" id="cn-reset">Replace link</button></div>'
      :'<div class="cn-banner">Her page link is kept by the admins, because it shows her prices.</div>')+
      (cards?'<div class="cn-cards">'+cards+'</div>':'<div class="cn-banner">No China orders yet. Start one, or pick China on an order in Orders.</div>')+
      '<div class="cn-wrapbox"><div><b style="color:var(--ink)">Your usual buy</b><div class="cn-meta">Every new line starts with these picked. You can still change them on any line.</div></div><div class="cn-defs">'+
      ['kind','dial','hands','movement'].map(function(k){
        var f=FIELDS.filter(function(x){return x.k===k;})[0], cur=(d.defaults||{})[k]||'';
        return '<div class="cn-fld"><span class="lab">'+esc(f.label)+'</span><div class="cn-opts">'+f.opts.map(function(x){
          return '<button type="button" class="cn-opt" data-def="'+k+'" data-v="'+esc(x)+'" aria-pressed="'+(cur===x)+'">'+esc(x)+'</button>';}).join('')+'</div></div>';
      }).join('')+'</div></div>';
    $('cn-new').onclick=function(){post('/create',{}).then(function(r){location.hash='CN-'+('000'+r.id).slice(-4);}).catch(fail);};
    if($('cn-copylink')) $('cn-copylink').onclick=function(){copy(d.link,'Link copied. Send it to her once; it stays the same.');};
    $('cn-rename').onclick=function(){var n=window.prompt('Supplier name (she sees this on her page):',d.supplier);if(n)post('/supplier/rename',{name:n}).then(showList).catch(fail);};
    if($('cn-reset')) $('cn-reset').onclick=function(){
      if(window.confirm('Replace her link? The old link stops working at once and you must send her the new one.'))
        post('/link/reset',{}).then(function(){cnToast('New link made. Send it to her.');showList();}).catch(fail);};
  }).catch(function(e){$('cn-root').innerHTML='<div class="cn-banner warn">'+esc(e.message)+'</div>';});
}
function fail(e){cnToast(e.message);}

/* ---------------- one order ---------------- */
function showOrder(code){
  var go=function(){api('/order?id='+idOf(code)).then(function(d){CUR=d;draw();}).catch(function(e){
    $('cn-root').innerHTML='<a class="cn-back" href="#">&larr; All China orders</a><div class="cn-banner warn">'+esc(e.message)+'</div>';});};
  if(LIST) go(); else api('/list').then(function(d){LIST=d;go();}).catch(fail);
}
var pollT;
function set(d){
  /* when the automatic fill finishes, open only the lines that still need a pick */
  if(CUR&&CUR.id===d.id&&CUR.filling&&!d.filling) d.lines.forEach(function(l){if(l.missing.length)OPENL[l.id]=true;});
  CUR=d;draw();
}
function poll(){
  if(!CUR||!CUR.filling) return;
  var a=document.activeElement, typing=a&&a.matches&&a.matches('input')&&a.type!=='file';
  if(typing||!$('cn-modal').hidden){pollT=setTimeout(poll,2500);return;}
  api('/order?id='+CUR.id).then(function(d){if(CUR&&CUR.id===d.id)set(d);}).catch(function(){pollT=setTimeout(poll,5000);});
}
function draw(){
  var y=window.scrollY, o=CUR;
  var tabs='<div class="cn-tabs" role="tablist">'+[['order','1. Your order'],['sheet','2. The sheet'],['her','3. Her version']].map(function(t){
    return '<button type="button" role="tab" data-tab="'+t[0]+'" aria-selected="'+(TAB===t[0])+'">'+t[1]+'</button>';}).join('')+'</div>';
  $('cn-root').innerHTML='<a class="cn-back" href="#">&larr; All China orders</a>'+tabs+'<div id="cn-view" class="cn-page"></div>';
  $('cn-view').innerHTML=TAB==='order'?orderTab(o):(TAB==='sheet'?sheetTab(o):herTab(o));
  window.scrollTo(0,y);
  clearTimeout(pollT); if(o.filling) pollT=setTimeout(poll,2500);
}
function gate(o){
  var why, btn='';
  if(o.status==='cancelled'){why='<p class="why">This order is cancelled. She sees it marked cancelled.</p>';}
  else if(!o.editable){why='<p class="fine">'+(o.status==='shipped'?'On its way from China.':'Received.')+' The lines are locked.</p>';}
  else if(!o.lines.length){why='<p class="why">Add a line to begin.</p>';btn='<button type="button" class="cn-btn primary" disabled>Send to supplier</button>';}
  else if(o.bad.length){why='<p class="why">Line '+o.bad.join(', ')+' still needs details. Fill them in to send.</p>';btn='<button type="button" class="cn-btn primary" disabled>'+(o.version?'Send update':'Send to supplier')+'</button>';}
  else if(!o.version){why='<p class="fine">Every line is complete.</p>';btn='<button type="button" class="cn-btn primary" data-act="send">Send to supplier</button>';}
  else if(o.pending.length){why='<p class="why">You have changes she has not seen. She still has version '+o.version+'.</p>';btn='<button type="button" class="cn-btn primary" data-act="send">Send as version '+(o.version+1)+'</button>';}
  else {why='<p class="fine">She has this exact order on her page.</p>';btn='<button type="button" class="cn-btn" data-tab="sheet">See the sheet</button>';}
  var more='';
  if(o.status==='draft'&&!o.version) more='<button type="button" class="cn-btn danger" data-act="delete">Delete draft</button>';
  if(o.status==='sent') more='<button type="button" class="cn-btn" data-act="shipped">Confirm shipped</button><button type="button" class="cn-btn" data-act="received">Mark received</button><button type="button" class="cn-btn danger" data-act="cancelled">Cancel order</button>';
  if(o.status==='shipped') more='<button type="button" class="cn-btn" data-act="received">Mark received</button><button type="button" class="cn-btn danger" data-act="cancelled">Cancel order</button>';
  if(o.status==='draft'&&o.version) more='<button type="button" class="cn-btn danger" data-act="cancelled">Cancel order</button>';
  return '<div class="cn-gate"><div class="m"><h2>Order '+o.code+' '+chip(o.status,o.version?', version '+o.version:'')+'</h2>'+
    '<p>'+o.lines.length+' lines, '+o.pieces+' pieces. Ships to our India address.</p>'+why+
    (o.filling?'<p class="check">Reading the store listing and the photos. Details are still being filled in.</p>'
      :(o.unchecked?'<p class="check">'+o.unchecked+' details were filled in automatically and are not checked yet. Open the lines marked Check.</p>':''))+
    '</div>'+btn+'</div>'+
    (o.her_shipped&&o.status==='sent'?'<div class="cn-banner">She marked this shipped on '+esc(o.her_shipped)+'. Tracking: <b>'+esc(o.tracking)+'</b>. Press Confirm shipped once you have checked it.</div>':'')+
    (o.tracking&&o.status!=='sent'?'<div class="cn-banner">Tracking from her: <b>'+esc(o.tracking)+'</b></div>':'')+
    (o.pending.length?'<div class="cn-wrapbox"><b style="color:var(--ink)">Not sent yet</b><ul class="cn-list">'+o.pending.map(function(t){return '<li>'+esc(t)+'</li>';}).join('')+'</ul></div>':'')+
    (more?'<div class="cn-row">'+more+'</div>':'');
}
function field(f,l,o){
  var spec=l.spec; if(!active(f,spec)) return '';
  var val=spec[f.k]||'', miss=!val, locked=f.lock&&spec.kind==='Complete watch', dis=(!o.editable||locked)?' disabled':'', inner;
  var src=(o.editable&&l.auto&&l.auto[f.k])||'';
  if(f.text){
    inner='<input class="cn-txt" data-f="'+f.k+'" data-l="'+l.id+'" value="'+esc(val)+'" maxlength="120" placeholder="'+esc(f.ph||'')+'" aria-label="'+esc(f.label)+'"'+(o.editable?'':' disabled')+'>';
  } else {
    var known=f.opts.indexOf(val)>=0;
    inner='<div class="cn-opts" role="group" aria-label="'+esc(f.label)+'">'+f.opts.map(function(x){
      return '<button type="button" class="cn-opt" data-f="'+f.k+'" data-l="'+l.id+'" data-v="'+esc(x)+'" aria-pressed="'+(val===x)+'"'+dis+'>'+esc(x)+'</button>';}).join('')+
      (f.other?'<input class="cn-txt cn-other" data-f="'+f.k+'" data-l="'+l.id+'" value="'+esc(known?'':val)+'" maxlength="60" placeholder="Other" aria-label="'+esc(f.label)+', other"'+dis+'>':'')+'</div>'+
      (locked?'<div class="lock">A complete watch always includes this.</div>':'');
  }
  return '<div class="cn-fld'+(miss?' miss':'')+(src?' auto':'')+'"><span class="lab">'+esc(f.label)+
    (src?'<button type="button" class="cn-src" data-ok="'+f.k+'" data-l="'+l.id+'" title="Tap if this is right">'+esc(src)+' · tap if right</button>':'')+
    '</span>'+inner+(miss?'<div class="hint">Needed before sending.</div>':'')+'</div>';
}
function lineHtml(l,o){
  var busy=o.editable&&(l.auto_state==='queued'||l.auto_state==='running');
  var open=!!OPENL[l.id], state=busy?'<span class="cn-chip neutral">Reading…</span>'
    :(l.missing.length?'<span class="cn-chip bad">'+l.missing.length+' missing</span>'
    :(o.editable&&l.unchecked?'<span class="cn-chip gold">Check '+l.unchecked+'</span>'
    :(l.changed?'<span class="cn-chip gold">Changed</span>':'<span class="cn-chip ok">Ready</span>')));
  var thumbs=l.photos.length?l.photos.slice(0,2).map(function(p){return '<img src="'+CN_PHOTO(o.code,p)+'" alt="Reference photo" data-z loading="lazy">';}).join(''):'<span class="none">No photo</span>';
  var h='<article class="cn-line'+(l.missing.length?' bad':'')+'"><div class="cn-lhead" role="button" tabindex="0" data-toggle="'+l.id+'" aria-expanded="'+open+'">'+
    '<span class="cn-lno">'+l.no+'</span><span class="cn-lph cn-ph">'+thumbs+'</span>'+
    '<span class="cn-lmain"><b>'+esc(l.title||l.summary)+'</b><span>'+esc(l.summary)+'</span><span class="ref">'+esc(l.ref)+'</span></span>'+
    '<span class="cn-lend"><span class="cn-lqty">&times;'+l.qty+'</span>'+state+'</span></div>';
  if(!open) return h+'</article>';
  var ed=o.editable, top='';
  if(busy) top='<div class="cn-fld wide"><div class="cn-banner cn-auto">Reading the store listing and the photo. Details appear here in a moment.</div></div>';
  else if(ed&&(l.unchecked||l.auto_note)) top='<div class="cn-fld wide"><div class="cn-banner cn-auto">'+
    (l.unchecked?'<b>'+l.unchecked+' details were filled in automatically</b> and are marked below'+(l.same_as?' (some are copied from '+esc(l.same_as)+')':'')+'. Change any that are wrong, then press All correct. ':'')+
    esc(l.auto_note)+(l.unchecked?'<div class="cn-row" style="margin-top:8px"><button type="button" class="cn-btn" data-allok="'+l.id+'">All correct</button></div>':'')+'</div></div>';
  h+='<div class="cn-lbody">'+top+FIELDS.map(function(f){return field(f,l,o);}).join('')+
    '<div class="cn-fld"><span class="lab">Quantity</span><span class="cn-step"><button type="button" data-q="'+l.id+'" data-d="-1" aria-label="One less"'+(ed?'':' disabled')+'>&minus;</button>'+
    '<input data-qty="'+l.id+'" inputmode="numeric" value="'+l.qty+'" aria-label="Quantity"'+(ed?'':' disabled')+'><button type="button" data-q="'+l.id+'" data-d="1" aria-label="One more"'+(ed?'':' disabled')+'>+</button></span></div>'+
    '<div class="cn-fld"><span class="lab">Note for the supplier (she will see this)</span><input class="cn-txt" data-f="note" data-l="'+l.id+'" value="'+esc(l.spec.note||'')+'" maxlength="300" placeholder="Only what the choices do not cover. No customer details."'+(ed?'':' disabled')+'></div>'+
    '<div class="cn-fld wide'+(l.photos.length?'':' miss')+'"><span class="lab">Photos</span><div class="cn-thumbs cn-ph">'+l.photos.map(function(p){
      return '<span class="cn-hp"><img src="'+CN_PHOTO(o.code,p)+'" alt="Reference photo" data-z tabindex="0" loading="lazy">'+(ed?'<button type="button" data-pdel="'+esc(p)+'" data-l="'+l.id+'" aria-label="Remove this photo">&times;</button>':'')+'</span>';}).join('')+
      (ed?'<span class="cn-btn cn-file">Add photo<input type="file" accept="image/*" multiple data-up="'+l.id+'" aria-label="Add photo"></span>':'')+'</div>'+
      (l.photos.length?'':'<div class="hint">Needed before sending. The photo is the main brief.</div>')+'</div>'+
    (ed?'<div class="cn-fld wide"><div class="cn-row"><button type="button" class="cn-btn" data-reread="'+l.id+'"'+(busy?' disabled':'')+'>Read listing and photo again</button>'+
      '<button type="button" class="cn-btn danger" data-rm="'+l.id+'">Remove this line</button></div></div>':'')+'</div>';
  return h+'</article>';
}
function orderTab(o){
  return gate(o)+o.lines.map(function(l){return lineHtml(l,o);}).join('')+
    (o.editable?'<div class="cn-row"><button type="button" class="cn-btn" data-act="pick">Add from Orders</button><button type="button" class="cn-btn" data-act="stock">Add stock or parts line</button></div>':'');
}
function downloads(o,view){
  return '<div class="cn-row">'+[['xlsx','Download Excel'],['pdf','Download PDF'],['png','Download image']].map(function(x){
    return '<a class="cn-btn" href="'+API+'/export?id='+o.id+'&view='+view+'&fmt='+x[0]+'">'+x[1]+'</a>';}).join('')+'</div>';
}
function sheetTab(o){
  if(!o.sheet) return '<div class="cn-banner">Not sent yet. The sheet is made when you press Send on the first tab.</div>';
  var m=o.sheet;
  return (o.pending.length?'<div class="cn-banner warn">You have changes that are not sent. This is version '+o.version+', the one she has.</div>':'')+
    '<div class="cn-wrapbox"><div class="cn-shead"><div><h2>Order '+m.code+'</h2><div class="cn-meta">From Timelabs Co. '+esc(m.date)+'. Ship to our India address.</div></div>'+
    '<div class="cn-meta">Version '+m.version+' · '+m.lines.length+' lines · <b>'+m.pieces+' pieces</b></div></div>'+cnSheet(m)+downloads(o,'sent')+
    (LIST.link?'<div class="cn-row"><button type="button" class="cn-btn" data-act="msg">Copy a message for her</button><span class="cn-meta">The sheet is already on her page. The message only tells her to look.</span></div>':'')+'</div>';
}
function herTab(o){
  if(!o.version) return '<div class="cn-banner">Not sent yet. Her version shows here after she opens the order and types in it.</div>';
  if(!o.her) return '<div class="cn-banner">She has not typed anything on this order yet.</div>';
  var m=o.her;
  return (o.her_changes.length?'<div class="cn-wrapbox"><b style="color:var(--ink)">What she changed</b><ul class="cn-list">'+o.her_changes.map(function(t){return '<li>'+esc(t)+'</li>';}).join('')+'</ul></div>':'')+
    '<div class="cn-wrapbox"><div class="cn-shead"><div><h2>Her version</h2><div class="cn-meta">The same sheet with what she typed'+(o.her_updated?', last edited '+esc(o.her_updated):'')+'.</div></div>'+
    '<div class="cn-meta">'+m.her_pieces+' pieces'+(o.admin?' · product cost <b>'+(m.cost?'$'+esc(m.cost):'not priced yet')+'</b>':'')+'</div></div>'+
    (o.admin?'':'<div class="cn-banner">Her prices are shown to admins only.</div>')+cnSheet(m)+
    (m.parcel_photos.length?'<div><div class="cn-meta" style="margin-bottom:6px">Parcel photos from her</div><div class="cn-thumbs cn-ph">'+cnImgs(m.code,m.parcel_photos)+'</div></div>':'')+downloads(o,'her')+'</div>';
}

/* ---------------- actions ---------------- */
function update(line,body){body.line=line;post('/line/update',body).then(set).catch(function(e){fail(e);draw();});}
document.addEventListener('click',function(e){
  var t=e.target; if(!t.closest) return;
  if(t.closest('img[data-z]')) return;
  var tab=t.closest('[data-tab]'); if(tab&&CUR){TAB=tab.dataset.tab;draw();window.scrollTo(0,0);return;}
  var def=t.closest('[data-def]'); if(def){var dp={};dp[def.dataset.def]=def.getAttribute('aria-pressed')==='true'?'':def.dataset.v;post('/defaults',dp).then(showList).catch(fail);return;}
  var okb=t.closest('[data-ok]'); if(okb&&CUR){update(+okb.dataset.l,{confirm:[okb.dataset.ok]});return;}
  var allok=t.closest('[data-allok]'); if(allok&&CUR){update(+allok.dataset.allok,{confirm:'all'});return;}
  var rr=t.closest('[data-reread]'); if(rr&&CUR){post('/line/autofill',{line:+rr.dataset.reread}).then(set).catch(fail);return;}
  /* a second tap on a picked choice clears it, unless the choice was filled in
     automatically: then the tap means "yes, that is right" */
  var opt=t.closest('.cn-opt'); if(opt&&CUR){
    var ln=CUR.lines.filter(function(x){return x.id==opt.dataset.l;})[0], auto=ln&&ln.auto&&ln.auto[opt.dataset.f], sp={};
    sp[opt.dataset.f]=(opt.getAttribute('aria-pressed')==='true'&&!auto)?'':opt.dataset.v;update(+opt.dataset.l,{spec:sp});return;}
  var q=t.closest('[data-q]'); if(q&&CUR){var l=CUR.lines.filter(function(x){return x.id==q.dataset.q;})[0];update(l.id,{qty:Math.max(1,l.qty+(+q.dataset.d))});return;}
  var pd=t.closest('[data-pdel]'); if(pd&&CUR){post('/line/photo/remove',{line:+pd.dataset.l,name:pd.dataset.pdel}).then(set).catch(fail);return;}
  var rm=t.closest('[data-rm]'); if(rm&&CUR){if(window.confirm('Remove this line from the order?'))post('/line/remove',{line:+rm.dataset.rm}).then(set).catch(fail);return;}
  var tg=t.closest('[data-toggle]'); if(tg&&CUR){OPENL[tg.dataset.toggle]=!OPENL[tg.dataset.toggle];draw();return;}
  var a=t.closest('[data-act]'); if(!a||!CUR) return;
  var act=a.dataset.act, id=CUR.id;
  if(act==='send'){
    var words=CUR.version?'Send version '+(CUR.version+1)+' to her? Changed lines will be marked on her page.':'Send this order to her? It appears on her page at once.';
    if(CUR.unchecked) words=CUR.unchecked+' details were filled in automatically and have not been checked.\n\n'+words;
    if(window.confirm(words)) post('/send',{id:id}).then(function(d){set(d);cnToast('Sent. Version '+d.version+' is on her page.');}).catch(fail);
  } else if(act==='shipped'||act==='received'||act==='cancelled'){
    var ask={shipped:'Confirm this order has shipped from China? The orders on it move to Shipped from China.',received:'Mark this order received in India? The orders on it move to Received.',cancelled:'Cancel this China order? She will see it as cancelled, and its orders go back to Pending.'}[act];
    if(window.confirm(ask)) post('/status',{id:id,to:act}).then(set).catch(fail);
  } else if(act==='delete'){
    if(window.confirm('Delete this draft?')) post('/delete',{id:id}).then(function(){location.hash='';}).catch(fail);
  } else if(act==='stock'){
    var name=window.prompt('Name this line for yourself (she will not see it). For example: Stardust 36mm stock');
    if(name) post('/line/add',{id:id,title:name}).then(function(d){set(d);}).catch(fail);
  } else if(act==='pick'){ openPick(); }
  else if(act==='msg'){ copy('Hello, order '+CUR.code+' (version '+CUR.version+') is on your page: '+LIST.link,'Message copied.'); }
});
document.addEventListener('keydown',function(e){if((e.key==='Enter'||e.key===' ')&&e.target.dataset&&e.target.dataset.toggle){e.preventDefault();e.target.click();}});
document.addEventListener('change',function(e){
  var el=e.target; if(!CUR||!el.dataset) return;
  if(el.dataset.up){
    var files=Array.prototype.slice.call(el.files||[]), line=el.dataset.up, chain=Promise.resolve(); if(!files.length) return;
    cnToast('Adding photo…');
    files.forEach(function(f){chain=chain.then(function(){return cnShrink(f);}).then(function(b){
      return api('/line/photo?line='+line,{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:b});}).then(function(d){CUR=d;});});
    chain.then(function(){draw();cnToast('Photo added.');}).catch(function(err){draw();fail(err);});
    return;
  }
  if(el.dataset.qty){update(+el.dataset.qty,{qty:parseInt(el.value,10)||1});return;}
  if(el.dataset.f&&el.tagName==='INPUT'){var sp={};sp[el.dataset.f]=el.value;update(+el.dataset.l,{spec:sp});}
});
function openPick(){
  api('/candidates').then(function(d){
    var rows=d.orders.map(function(o){return '<label><input type="checkbox" value="'+o.id+'"><span><b>#'+esc(o.order_no||o.id)+'</b> '+esc(o.product)+'</span><span class="cn-meta">&times;'+o.qty+(o.photo?'':' · no photo')+'</span></label>';}).join('');
    $('cn-pickbody').innerHTML=rows||'<div class="cn-banner">No pending orders are free. Orders already with Hannan or on another China order are not listed.</div>';
    $('cn-modal').hidden=false;
  }).catch(fail);
}
function closePick(){$('cn-modal').hidden=true;}
function addPicked(){
  var ids=Array.prototype.map.call($('cn-pickbody').querySelectorAll('input:checked'),function(x){return +x.value;});
  if(!ids.length){closePick();return;}
  post('/line/add',{id:CUR.id,order_ids:ids}).then(function(d){
    closePick(); if(!d.filling) d.lines.forEach(function(l){if(l.missing.length&&ids.indexOf(l.order_id)>=0)OPENL[l.id]=true;});
    set(d); if(d.skipped&&d.skipped.length)cnToast(d.skipped[0]);
  }).catch(fail);
}
function route(){
  var h=location.hash.slice(1);
  if(/^CN-\d+$/.test(h)){ if(!CUR||CUR.code!==h){TAB='order';OPENL={};} showOrder(h); } else showList();
}
cnChrome();
$('cn-pickadd').onclick=addPicked; $('cn-pickclose').onclick=closePick;
$('cn-modal').addEventListener('click',function(e){if(e.target.id==='cn-modal')closePick();});
window.addEventListener('hashchange',route); route();
document.addEventListener('visibilitychange',function(){if(!document.hidden&&CUR&&!document.activeElement.matches('input'))showOrder(CUR.code);});
"""


def build():
    """Write the role-gated staff page. Data loads from the API at view time."""
    script = JS.replace("__FIELDS__", json.dumps(china_lib.FIELDS))
    doc = f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><title>China orders — Labs OS</title>
<style>{HUB_STYLE}{SHEET_CSS}{CSS}</style></head>
<body>
<div class="wrap">
  {hub_header("orders")}
  <main><div id="cn-root" class="cn-page"><p class="cn-meta">Loading…</p></div></main>
  {hub_footer()}
</div>
<div class="cn-modal" id="cn-modal" hidden><div class="cn-sheetbox" role="dialog" aria-modal="true" aria-label="Add from Orders">
  <h3>Add from Orders</h3><p class="cn-meta" style="margin:0">Pending orders that are not with Hannan and not on another China order.</p>
  <div class="cn-pick" id="cn-pickbody"></div>
  <div class="cn-row"><button type="button" class="cn-btn primary" id="cn-pickadd">Add to this order</button><button type="button" class="cn-btn" id="cn-pickclose">Close</button></div>
</div></div>
<script>{WHOAMI_JS}</script>
<script>{SHEET_JS}{script}</script>
</body></html>"""
    tmp = OUT + ".tmp"
    with open(tmp, "w") as f:
        f.write(doc)
    os.replace(tmp, OUT)
    try:
        os.chmod(OUT, 0o644)
    except OSError:
        pass
    os.system(f"chown www-data:www-data {OUT}")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    build()
