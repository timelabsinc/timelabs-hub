/* Labs Renders workspace.
 *
 * Kept as a real .js file rather than embedded in a Python f-string: every
 * brace in here would otherwise need doubling, which is how a stray quote in
 * a placeholder attribute silently broke the whole page once already.
 *
 * Shape: one router, five sections. A section fills the canvas (the big left
 * area) and the panel (the right inspector), and owns its own footer action.
 */
(function () {
  'use strict';

  var API = '/ops/agent/api';
  var SECTIONS = CONFIG.sections;
  var KEYS = SECTIONS.map(function (s) { return s.key; });
  var TITLES = {}, BLURBS = {};
  SECTIONS.forEach(function (s) { TITLES[s.key] = s.title; BLURBS[s.key] = s.blurb; });

  var S = {
    section: 'ask',
    project: null,
    projects: [],
    engines: null, keys: null, vertex: null, canKeys: false,
    gens: [], media: [], rules: [], library: null,
    selected: null,        // the generation shown in the hero
    ref: null,             // {url} an existing render used as the start image
    refData: null,         // or a data: URI from an upload
    refLabel: '',
    busy: false
  };

  // --- tiny helpers -------------------------------------------------------

  function el(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function jsonOrThrow(r) {
    return r.json().then(function (j) {
      if (!r.ok || j.error) throw new Error(j.error || ('HTTP ' + r.status));
      return j;
    });
  }
  function get(path) { return fetch(API + path).then(jsonOrThrow); }
  function post(path, body) {
    return fetch(API + path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(jsonOrThrow);
  }

  function msg(text, kind) {
    var m = el('msg');
    if (m) { m.textContent = text || ''; m.className = 'msg' + (kind ? ' ' + kind : ''); }
  }

  function on(id, ev, fn) { var n = el(id); if (n) n.addEventListener(ev, fn); }

  function each(sel, fn) {
    Array.prototype.forEach.call(document.querySelectorAll(sel), fn);
  }

  // --- router -------------------------------------------------------------

  function show(key, push) {
    if (KEYS.indexOf(key) < 0) key = 'ask';
    S.section = key;
    each('.railitem[data-section]', function (b) {
      b.setAttribute('aria-pressed', b.dataset.section === key);
    });
    el('cvtitle').textContent = TITLES[key];
    el('cvblurb').textContent = BLURBS[key];
    if (push && location.hash.slice(1) !== key) {
      try { history.replaceState(null, '', '#' + key); } catch (e) {}
    }
    draw();
  }

  function draw() {
    el('cvactions').innerHTML = '';
    ({ ask: drawAsk, media: drawMedia, parts: drawParts,
       rules: drawRules, engines: drawEngines }[S.section] || drawAsk)();
  }

  // --- canvas: hero + filmstrip ------------------------------------------

  function heroHtml() {
    var g = S.selected;
    if (g && g.file_path) {
      return '<div class="hero"><img id="heroimg" src="' + API + '/renders/image/' +
        g.id + '" alt=""></div>' + heroBar(g);
    }
    return '<div class="hero"><div class="drop" id="drop">' +
      '<h3>Nothing rendered yet</h3>' +
      '<p>Describe what you want on the right, or drop a photo here to use it as ' +
      'the starting image. Starting from a real photo is what keeps the case, ' +
      'bracelet and hands identical across a set.</p>' +
      '<button class="btn" id="btn-browse">Choose a photo</button>' +
      '<input type="file" id="dropfile" accept="image/png,image/jpeg,image/webp" hidden>' +
      '</div></div>';
  }

  function heroBar(g) {
    var bits = [g.model || g.engine, g.seconds ? g.seconds + 's' : '',
                (g.created_at || '').slice(0, 16)].filter(Boolean);
    var verdict = g.verdict
      ? '<span class="chip ' + g.verdict + '">' + g.verdict + '</span>' : '';
    return '<div class="herobar">' +
      '<span class="heroname">' + esc(g.asked) + '</span>' + verdict +
      '<span class="herometa">' + esc(bits.join(' · ')) + '</span>' +
      '<span style="flex:1"></span>' +
      '<button class="btn" data-v="kept" data-id="' + g.id + '">Keep</button>' +
      '<button class="btn" data-v="rejected" data-id="' + g.id + '">Reject</button>' +
      '<button class="btn" id="btn-useref">Start from this</button>' +
      '<a class="btn" href="' + API + '/renders/image/' + g.id +
      '" target="_blank" rel="noopener">Open</a></div>';
  }

  function stripHtml() {
    var done = S.gens.filter(function (g) { return g.status === 'done' && g.file_path; });
    if (!done.length) return '';
    return '<div class="strip">' + done.map(function (g) {
      return '<button class="frame" type="button" data-gen="' + g.id + '" ' +
        'aria-pressed="' + (S.selected && S.selected.id === g.id) + '">' +
        '<img loading="lazy" src="' + API + '/renders/image/' + g.id + '" alt="">' +
        '<div class="fcap">' + esc((g.asked || '').slice(0, 26)) + '</div></button>';
    }).join('') + '</div>';
  }

  function wireHero() {
    each('.frame[data-gen]', function (b) {
      b.addEventListener('click', function () {
        S.selected = S.gens.filter(function (g) { return g.id === +b.dataset.gen; })[0] || null;
        draw();
      });
    });
    each('[data-v]', function (b) {
      b.addEventListener('click', function () {
        post('/renders/verdict', { id: +b.dataset.id, verdict: b.dataset.v })
          .then(loadProject).catch(function (e) { msg(e.message, 'bad'); });
      });
    });
    on('btn-useref', 'click', function () {
      if (!S.selected) return;
      useRef('/renders/image/' + S.selected.id, S.selected.asked);
    });
    on('btn-browse', 'click', function () { el('dropfile').click(); });
    on('dropfile', 'change', function (ev) { takeFile(ev.target.files && ev.target.files[0]); });
    wireDrop(el('drop'));
  }

  function wireDrop(zone) {
    if (!zone) return;
    ['dragenter', 'dragover'].forEach(function (t) {
      zone.addEventListener(t, function (e) {
        e.preventDefault(); zone.classList.add('hot');
      });
    });
    ['dragleave', 'drop'].forEach(function (t) {
      zone.addEventListener(t, function (e) {
        e.preventDefault(); zone.classList.remove('hot');
      });
    });
    zone.addEventListener('drop', function (e) {
      takeFile(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]);
    });
  }

  function takeFile(f) {
    if (!f) return;
    if (!/^image\//.test(f.type)) { msg('That is not an image.', 'bad'); return; }
    if (f.size > 8 * 1024 * 1024) { msg('That image is over 8 MB.', 'bad'); return; }
    var rd = new FileReader();
    rd.onload = function () {
      S.refData = rd.result; S.ref = null; S.refLabel = f.name;
      drawPanel(); msg('Using ' + f.name + ' as the starting image.', 'ok');
    };
    rd.readAsDataURL(f);
  }

  function useRef(url, label) {
    S.ref = url; S.refData = null; S.refLabel = label || 'selected image';
    show('ask', true);
    msg('Starting from that image.', 'ok');
  }

  // --- section: Make ------------------------------------------------------

  function drawAsk() {
    var body = el('cvbody');
    body.className = 'cvbody stagey';
    body.innerHTML = heroHtml() + stripHtml();
    wireHero();
    drawPanel();
  }

  var QUICK = ['on a wrist', 'on dark slate', 'macro of the dial',
               'same but matte', 'on a rubber strap', 'three-quarter angle'];

  function drawPanel() {
    if (S.section !== 'ask') return;
    var pb = el('pbody'), pf = el('pfoot');
    pb.innerHTML =
      '<div class="pgroup"><h3>Project</h3><select id="projsel"></select>' +
      '<div class="row"><input type="text" id="newproj" placeholder="New project name">' +
      '<button class="btn" id="btn-newproj">Add</button></div></div>' +

      '<div class="pgroup"><h3>Ask</h3>' +
      '<textarea id="asked" placeholder="the same case with a deep matte green dial"></textarea>' +
      '<div class="chips" id="chips"></div>' +
      '<div id="refbox"></div>' +
      '<div class="row"><button class="btn" id="btn-pick">Add a starting image</button>' +
      '<input type="file" id="pickfile" accept="image/png,image/jpeg,image/webp" hidden></div>' +
      '<p class="hint">Everything in Rules and the brief goes in automatically. ' +
      'Type only what changes.</p>' +
      '<p class="msg" id="msg"></p></div>' +

      '<div class="pgroup"><h3>Brief</h3>' +
      '<textarea id="brief" placeholder="What is this project for? What must stay true?"></textarea>' +
      '<div class="row"><button class="btn" id="btn-brief">Save brief</button></div></div>';

    pf.innerHTML = '<button class="btn primary big" id="btn-gen">Generate</button>' +
      '<p class="hint" id="enghint" style="text-align:center"></p>';

    paintProjects();
    paintChips();
    paintRef();
    paintEngineHint();

    var p = S.projects.filter(function (x) { return x.id === S.project; })[0];
    if (p && el('brief')) el('brief').value = p.brief || '';

    on('projsel', 'change', function () {
      S.project = +this.value || null; S.selected = null; loadProject();
    });
    on('btn-newproj', 'click', function () {
      var name = el('newproj').value.trim();
      if (!name) return;
      post('/renders/project/new', { name: name })
        .then(function (j) { el('newproj').value = ''; return loadProjects(j.id); })
        .catch(function (e) { msg(e.message, 'bad'); });
    });
    on('btn-brief', 'click', function () {
      post('/renders/project/save', { id: S.project, brief: el('brief').value })
        .then(function () { msg('Brief saved.', 'ok'); return loadProjects(S.project); })
        .catch(function (e) { msg(e.message, 'bad'); });
    });
    on('btn-pick', 'click', function () { el('pickfile').click(); });
    on('pickfile', 'change', function (ev) { takeFile(ev.target.files && ev.target.files[0]); });
    on('btn-gen', 'click', generate);

    var t = el('asked');
    if (t) t.addEventListener('keydown', function (e) {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); generate(); }
    });
  }

  function paintProjects() {
    var sel = el('projsel');
    if (!sel) return;
    sel.innerHTML = S.projects.map(function (p) {
      return '<option value="' + p.id + '"' + (p.id === S.project ? ' selected' : '') +
        '>' + esc(p.name) + ' (' + (p.generations || 0) + ')</option>';
    }).join('') || '<option value="">No projects yet</option>';
  }

  function paintChips() {
    var box = el('chips');
    if (!box) return;
    box.innerHTML = QUICK.map(function (q) {
      return '<button type="button" data-q="' + esc(q) + '">' + esc(q) + '</button>';
    }).join('');
    each('[data-q]', function (b) {
      b.addEventListener('click', function () {
        var t = el('asked');
        t.value = (t.value.trim() ? t.value.trim() + ', ' : '') + b.dataset.q;
        t.focus();
      });
    });
  }

  function paintRef() {
    var box = el('refbox');
    if (!box) return;
    if (!S.ref && !S.refData) { box.innerHTML = ''; return; }
    var src = S.refData || (API + S.ref);
    box.innerHTML = '<div class="refcard"><img src="' + src + '" alt="">' +
      '<span>' + esc(S.refLabel) + '</span>' +
      '<button class="btn" id="btn-clearref" style="font-size:11.5px;padding:3px 9px">Clear</button></div>';
    on('btn-clearref', 'click', function () {
      S.ref = null; S.refData = null; S.refLabel = ''; paintRef();
    });
  }

  function paintEngineHint() {
    var n = el('enghint');
    if (!n || !S.engines) return;
    var names = { vertex: 'Vertex AI', gemini: 'Gemini', fal: 'fal.ai',
                  hf_space: 'Hugging Face', codex: 'ChatGPT' };
    // Report the order the server will actually try, not object key order.
    var order = ['vertex', 'gemini', 'fal', 'hf_space', 'codex'].filter(function (k) {
      return S.engines[k] && S.engines[k].ready;
    });
    n.innerHTML = order.length
      ? 'Runs on ' + esc(names[order[0]]) +
        (order.length > 1 ? ', falling back to ' +
          order.slice(1).map(function (k) { return esc(names[k]); }).join(', ') : '')
      : 'No model connected. Open <b>Engines</b>.';
  }

  function generate() {
    var asked = (el('asked') || {}).value;
    asked = (asked || '').trim();
    if (!asked) { msg('Say what you want first.', 'bad'); return; }
    if (S.busy) return;
    S.busy = true;
    var btn = el('btn-gen');
    if (btn) { btn.disabled = true; btn.textContent = 'Rendering…'; }
    msg('Writing the prompt from your rules, then rendering. Usually 10–20 seconds.');
    post('/renders/generate', {
      project_id: S.project, asked: asked,
      control: S.refData || null, control_url: S.ref || null,
      control_label: S.refLabel
    })
      .then(function (j) {
        if (j.status === 'done') {
          msg('Done in ' + (j.seconds || '?') + 's on ' + (j.model || j.engine) + '.', 'ok');
          el('asked').value = '';
        } else {
          msg('Failed: ' + (j.error || 'unknown'), 'bad');
        }
        return loadProject(j.id);
      })
      .catch(function (e) { msg(e.message, 'bad'); })
      .then(function () {
        S.busy = false;
        var b = el('btn-gen');
        if (b) { b.disabled = false; b.textContent = 'Generate'; }
      });
  }

  // --- section: Media -----------------------------------------------------

  function drawMedia() {
    var body = el('cvbody');
    body.className = 'cvbody';
    body.innerHTML = '<div class="ghost">Loading…</div>';
    el('pbody').innerHTML = '<div class="pgroup"><h3>Media</h3>' +
      '<p class="hint">Everything this project has produced. Click any image to ' +
      'make it the starting point for your next ask, which is what holds the ' +
      'hardware steady across a set.</p></div>';
    el('pfoot').innerHTML = '';
    get('/renders/media?project_id=' + S.project).then(function (j) {
      S.media = j.media || [];
      if (!S.media.length) {
        body.innerHTML = '<div class="ghost">Nothing here yet.</div>';
        return;
      }
      body.innerHTML = '<div class="grid secgrid">' + S.media.map(function (m) {
        var chip = m.verdict ? ' <span class="chip ' + m.verdict + '">' + m.verdict + '</span>' : '';
        return '<button class="tile" type="button" data-url="' + esc(m.url) + '" ' +
          'data-label="' + esc(m.label || '') + '">' +
          '<img loading="lazy" src="' + API + esc(m.url) + '" alt="">' +
          '<div class="tile-m"><div class="tile-t">' + esc(m.label || m.kind) + '</div>' +
          '<div class="tile-s">' + esc(m.kind) + ' · ' + esc(m.meta || '') + chip +
          '</div></div></button>';
      }).join('') + '</div>';
      each('.tile[data-url]', function (t) {
        t.addEventListener('click', function () { useRef(t.dataset.url, t.dataset.label); });
      });
    }).catch(function (e) {
      body.innerHTML = '<div class="ghost">' + esc(e.message) + '</div>';
    });
  }

  // --- section: Parts -----------------------------------------------------

  function library() {
    if (S.library) return Promise.resolve(S.library);
    return get('/studio/library').then(function (j) { S.library = j; return j; });
  }

  function drawParts() {
    var body = el('cvbody');
    body.className = 'cvbody';
    body.innerHTML = '<div class="ghost">Loading the library…</div>';
    el('pfoot').innerHTML = '';
    library().then(function (j) {
      var fam = (j.families || [])[0];
      if (!fam) { body.innerHTML = '<div class="ghost">No parts library yet.</div>'; return; }
      var total = 0, combos = 1;
      (fam.steps || fam.slots).forEach(function (sl) {
        var n = (fam.parts[sl] || []).length;
        if (n) { total += n; combos *= n; }
      });
      el('pbody').innerHTML = '<div class="pgroup"><h3>' + esc(fam.key) + '</h3>' +
        '<p class="hint">' + total + ' parts, ' + combos.toLocaleString('en-IN') +
        ' combinations. These are the real components a composite is built from, ' +
        'which is why the case can be identical across a whole batch.</p>' +
        '<p class="hint">A part that is missing here can be added from a straight-on ' +
        'photo of the loose part.</p></div>';
      var out = '';
      (fam.steps || fam.slots).forEach(function (slot) {
        var items = fam.parts[slot] || [];
        if (!items.length) return;
        out += '<h3 style="font-size:12px;text-transform:uppercase;letter-spacing:.06em;' +
          'color:var(--muted);margin:18px 0 9px">' + esc(slot) + ' · ' + items.length + '</h3>' +
          '<div class="grid">' + items.map(function (p) {
            return '<div class="tile" style="cursor:default">' +
              '<img loading="lazy" src="/ops/cfg-assets/thumbs/' + slot + '-' + p.id +
              '.webp" alt=""><div class="tile-m"><div class="tile-t">' + esc(p.name) +
              '</div><div class="tile-s">' + esc(p.id) +
              (p.price ? ' · +₹' + p.price : '') + '</div></div></div>';
          }).join('') + '</div>';
      });
      body.innerHTML = '<div class="secgrid">' + out + '</div>';
    }).catch(function (e) {
      body.innerHTML = '<div class="ghost">' + esc(e.message) + '</div>';
    });
  }

  // --- section: Rules -----------------------------------------------------

  function drawRules() {
    var body = el('cvbody');
    body.className = 'cvbody';
    body.innerHTML = '<div class="ghost">Loading…</div>';
    el('cvactions').innerHTML =
      '<button class="btn" id="btn-learn">Learn from my verdicts</button>';
    el('pbody').innerHTML = '<div class="pgroup"><h3>Add a rule</h3>' +
      '<input type="text" id="rl" placeholder="Short label">' +
      '<div class="row"><input type="text" id="rb" placeholder="The rule, as one sentence"></div>' +
      '<div class="row"><button class="btn" id="btn-addrule">Add</button></div>' +
      '<p class="msg" id="msg"></p>' +
      '<p class="hint">Every rule here is put into each prompt. Rules marked ' +
      '<b>learned</b> were distilled from what you kept and rejected. You can switch ' +
      'any of them off, and yours always win.</p></div>';
    el('pfoot').innerHTML = '';
    on('btn-learn', 'click', runLearn);
    on('btn-addrule', 'click', function () {
      post('/renders/rule', { project_id: S.project, label: el('rl').value, body: el('rb').value })
        .then(function (j) {
          S.rules = j.rules; el('rl').value = ''; el('rb').value = '';
          msg('Added.', 'ok'); paintRules();
        })
        .catch(function (e) { msg(e.message, 'bad'); });
    });
    get('/renders/rules?project_id=' + S.project + '&all=1')
      .then(function (j) { S.rules = j.rules; paintRules(); })
      .catch(function (e) { body.innerHTML = '<div class="ghost">' + esc(e.message) + '</div>'; });
  }

  function paintRules() {
    var body = el('cvbody');
    if (S.section !== 'rules') return;
    if (!S.rules.length) {
      body.innerHTML = '<div class="ghost">No rules yet.<br>Keep and reject a few ' +
        'renders, then press <b>Learn from my verdicts</b>.</div>';
      return;
    }
    body.innerHTML = '<div class="secgrid">' + S.rules.map(function (r) {
      var who = r.created_by === 'learned' ? 'learned' : 'owner';
      return '<div class="card' + (r.active ? '' : ' off') + '"><div class="card-h">' +
        '<span class="card-t">' + esc(r.label) + '</span>' +
        '<span><span class="chip ' + who + '">' + who + '</span> ' +
        '<button class="btn" data-toggle="' + r.id + '" data-active="' + r.active +
        '" style="font-size:11px;padding:3px 9px">' + (r.active ? 'Turn off' : 'Turn on') +
        '</button></span></div><div class="card-s">' + esc(r.body) + '</div></div>';
    }).join('') + '</div>';
    each('[data-toggle]', function (b) {
      b.addEventListener('click', function () {
        post('/renders/rule', { project_id: S.project, id: +b.dataset.toggle,
                                active: b.dataset.active !== '1' })
          .then(function () { return get('/renders/rules?project_id=' + S.project + '&all=1'); })
          .then(function (j) { S.rules = j.rules; paintRules(); })
          .catch(function (e) { msg(e.message, 'bad'); });
      });
    });
  }

  function runLearn() {
    var btn = el('btn-learn');
    if (btn) btn.disabled = true;
    msg('Reading your verdicts…');
    post('/renders/learn', { project_id: S.project })
      .then(function (j) {
        S.rules = j.rules || S.rules;
        var n = (j.added || []).length;
        msg(n ? 'Learned ' + n + ' new rule' + (n === 1 ? '' : 's') + ' from ' +
              j.considered + ' verdicts.'
              : (j.why || 'Nothing new to learn yet.'), n ? 'ok' : '');
        paintRules();
      })
      .catch(function (e) { msg(e.message, 'bad'); })
      .then(function () { if (btn) btn.disabled = false; });
  }

  // --- section: Engines ---------------------------------------------------

  function drawEngines() {
    var body = el('cvbody');
    body.className = 'cvbody';
    body.innerHTML = '<div class="ghost">Loading…</div>';
    el('pfoot').innerHTML = '';
    get('/renders/engines').then(function (j) {
      S.engines = j.engines; S.keys = j.keys; S.vertex = j.vertex;
      S.canKeys = j.can_edit_keys;
      paintEngines();
    }).catch(function (e) {
      body.innerHTML = '<div class="ghost">' + esc(e.message) + '</div>';
    });
  }

  var ENGINE_NAMES = { vertex: 'Google Cloud (Vertex AI)', gemini: 'Google Gemini',
                       fal: 'fal.ai', hf_space: 'Hugging Face', codex: 'ChatGPT' };

  function paintEngines() {
    var order = ['vertex', 'gemini', 'fal', 'hf_space', 'codex'];
    var out = '<div class="secgrid">';
    order.forEach(function (k) {
      var e = S.engines[k];
      if (!e) return;
      out += '<div class="card ' + (e.ready ? 'on' : 'idle') + '"><div class="card-h">' +
        '<span class="card-t">' + esc(ENGINE_NAMES[k] || k) + '</span>' +
        '<span class="card-c">' + esc(e.cost || '') + '</span></div>' +
        '<div class="card-s">' + esc(e.note || '') + '</div></div>';
    });
    out += '</div>';
    el('cvbody').innerHTML = out;

    var v = S.vertex || {};
    var pb = '<div class="pgroup"><h3>Google Cloud</h3>';
    if (v.connected) {
      pb += '<div class="card on"><div class="card-t">Connected</div>' +
        '<div class="card-s">' + esc(v.account || '') + '<br>project <b>' +
        esc(v.project || '') + '</b></div>' +
        '<div class="row"><select id="vregion">' + (v.regions || []).map(function (r) {
          return '<option value="' + r + '"' + (r === v.region ? ' selected' : '') +
            '>' + r + (r === 'global' ? ' (only one with image models)' : '') + '</option>';
        }).join('') + '</select></div>' +
        (S.canKeys ? '<div class="row"><button class="btn" id="btn-vregion">Save region</button>' +
          '<button class="btn" id="btn-vforget">Disconnect</button></div>' : '') +
        '</div>';
    } else if (S.canKeys) {
      pb += '<p class="hint">Paste the service-account JSON key. It needs only ' +
        '<b>roles/aiplatform.user</b> on one project, so it reaches Vertex AI and ' +
        'nothing else. Your AI Pro Cloud credits pay for it.</p>' +
        '<textarea id="vkey" placeholder="Paste the whole JSON key file here" ' +
        'style="font-family:var(--mono);font-size:12px"></textarea>' +
        '<div class="row"><button class="btn primary" id="btn-vsave">Connect</button></div>';
    } else {
      pb += '<p class="hint">Not connected. An admin can add it.</p>';
    }
    pb += '</div><div class="pgroup"><h3>Or an API key</h3>';
    Object.keys(S.keys || {}).forEach(function (k) {
      var s = S.keys[k];
      pb += '<div class="card ' + (s.set ? 'on' : 'idle') + '"><div class="card-h">' +
        '<span class="card-t">' + esc(s.label) + '</span>' +
        '<span class="card-c">' + (s.set ? esc(s.tail) : 'not set') + '</span></div>' +
        '<div class="card-s">' + esc(s.hint) + '</div>' +
        (S.canKeys ? '<div class="row"><input type="password" id="key-' + k +
          '" placeholder="Paste key" autocomplete="off">' +
          '<button class="btn" data-savekey="' + k + '">Save</button>' +
          (s.set ? '<button class="btn" data-forgetkey="' + k + '">Remove</button>' : '') +
          '</div>' : '') + '</div>';
    });
    pb += '<p class="msg" id="msg"></p>' +
      '<p class="hint">A key is checked against its provider before it is saved, and ' +
      'never shown again after.</p></div>';
    el('pbody').innerHTML = pb;

    on('btn-vsave', 'click', function () {
      var b = el('btn-vsave'); b.disabled = true;
      msg('Checking the key with Google…');
      post('/renders/vertex', { key: el('vkey').value })
        .then(afterEngineChange).catch(function (e) { msg(e.message, 'bad'); b.disabled = false; });
    });
    on('btn-vforget', 'click', function () {
      post('/renders/vertex', { forget: true }).then(afterEngineChange)
        .catch(function (e) { msg(e.message, 'bad'); });
    });
    on('btn-vregion', 'click', function () {
      post('/renders/vertex', { region: el('vregion').value }).then(afterEngineChange)
        .catch(function (e) { msg(e.message, 'bad'); });
    });
    each('[data-savekey]', function (b) {
      b.addEventListener('click', function () {
        var k = b.dataset.savekey;
        b.disabled = true; msg('Checking the key with the provider…');
        post('/renders/key', { provider: k, key: el('key-' + k).value })
          .then(afterEngineChange)
          .catch(function (e) { msg(e.message, 'bad'); b.disabled = false; });
      });
    });
    each('[data-forgetkey]', function (b) {
      b.addEventListener('click', function () {
        post('/renders/key', { provider: b.dataset.forgetkey, forget: true })
          .then(afterEngineChange).catch(function (e) { msg(e.message, 'bad'); });
      });
    });
  }

  function afterEngineChange(j) {
    if (j.engines) S.engines = j.engines;
    if (j.keys) S.keys = j.keys;
    if (j.vertex) S.vertex = j.vertex;
    msg(j.note || 'Saved.', 'ok');
    paintEngines();
  }

  // --- data ---------------------------------------------------------------

  function loadProjects(select) {
    return get('/renders/projects').then(function (j) {
      S.projects = j.projects || [];
      if (select) S.project = select;
      if (!S.project && S.projects.length) S.project = S.projects[0].id;
      return loadProject();
    });
  }

  function loadProject(selectGen) {
    if (!S.project) { draw(); return Promise.resolve(); }
    return get('/renders/project?id=' + S.project).then(function (j) {
      S.gens = j.generations || [];
      var done = S.gens.filter(function (g) { return g.status === 'done' && g.file_path; });
      if (selectGen) {
        S.selected = S.gens.filter(function (g) { return g.id === selectGen; })[0] || S.selected;
      }
      if (!S.selected || !S.gens.some(function (g) { return g.id === S.selected.id; })) {
        S.selected = done[0] || null;
      } else {
        // refresh the copy so a new verdict shows immediately
        S.selected = S.gens.filter(function (g) { return g.id === S.selected.id; })[0];
      }
      draw();
    });
  }

  // --- boot ---------------------------------------------------------------

  each('.railitem[data-section]', function (b) {
    b.addEventListener('click', function () { show(b.dataset.section, true); });
  });
  window.addEventListener('hashchange', function () {
    show(location.hash.slice(1) || 'ask', false);
  });
  on('btn-rail', 'click', function () {
    el('rail').classList.toggle('mini');
    try { localStorage.setItem('labs-renders-rail', el('rail').classList.contains('mini') ? '1' : '0'); } catch (e) {}
  });
  try {
    if (localStorage.getItem('labs-renders-rail') === '1') el('rail').classList.add('mini');
  } catch (e) {}

  S.section = location.hash.slice(1) || 'ask';
  get('/renders/engines').then(function (j) {
    S.engines = j.engines; S.keys = j.keys; S.vertex = j.vertex;
    S.canKeys = j.can_edit_keys;
    paintEngineHint();
  }).catch(function () {});
  loadProjects().then(function () { show(S.section, false); });
})();
