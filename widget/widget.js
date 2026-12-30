/* 智能客服挂件 —— 自包含，无第三方依赖。
   用法：<script src="https://你的域名/widget.js" data-key="租户KEY"></script>
   品牌化配置（LOGO / 主题色 / 客服名 / 位置）从服务端 /api/widget/config 读取，
   卖家在后台「独立站接入」里可视化配置，挂件自动生效，无需改代码。
   合规：仅在访客主动点击打开、主动发消息时请求；不主动弹窗、不追踪页面行为。
*/
(function () {
  var script = document.currentScript;
  var KEY = script && script.getAttribute('data-key');
  if (!KEY) { console.error('[智能客服] 缺少 data-key'); return; }
  var API = script.src.replace(/\/widget\.js.*$/, '');
  var storageKey = 'cs_widget_session_v3_' + KEY;
  var VISITOR = '', SESSION = '';
  try {
    var saved = JSON.parse(localStorage.getItem(storageKey) || '{}');
    VISITOR = saved.visitor_id || ''; SESSION = saved.session_token || '';
  } catch (_) {}
  var CHANNEL = 'widget';
  async function ensureSession() {
    if (VISITOR && SESSION) return;
    var response = await fetch(API + '/api/widget/session', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({key:KEY})
    });
    if (!response.ok) throw new Error('Session unavailable');
    var d = await response.json();
    VISITOR = d.visitor_id; SESSION = d.session_token;
    try {localStorage.setItem(storageKey, JSON.stringify(d));} catch (_) {}
  }
  // 界面语言：data-lang="zh|en|ru"，默认中文，向后兼容现有接入代码。
  var LANG = script.getAttribute('data-lang') || 'zh';
  if (['zh', 'en', 'ru'].indexOf(LANG) < 0) LANG = 'zh';
  var lastPollId = 0;          // 已收到的最后一条人工消息 id
  var pollTimer = null;        // 人工接管后的轮询句柄
  var humanMode = false;
  var pollBusy = false;
  var pollEpoch = 0;
  var closedNotified = false;

  // 挂件界面文案三语。注意：AI 的答复正文由服务端按知识库语言生成，
  // 这里只负责"界面"文字（欢迎语前缀 / 按钮 / 提示 / 状态）。
  var UI = {
    zh: {
      onlineAgent: '在线客服', greeting: '您好！有什么可以帮您？',
      title: '通常几分钟内回复', humanTag: '转人工', close: '关闭',
      placeholder: '输入您的问题…', send: '发送', online: '在线咨询',
      aiLabel: '【AI 智能助手】', history: '已为您同步历史对话记录，人工接入时无需重复描述。',
      humanDone: '人工客服已收到，正在为您处理…', humanOnline: '人工客服 · 在线', sessionClosed: '本次会话已结束。如仍需帮助，发送新消息即可开始新的咨询。',
      humanPrefix: '人工客服 · ', handoff: '已转人工 · 原因：',
      handoffTail: '（历史记录已同步，请稍候）',
      fail: '抱歉，服务暂时不可用，请稍后再试。', netfail: '网络异常，请稍后再试。'
    },
    en: {
      onlineAgent: 'Support', greeting: 'Hi! How can we help you today?',
      title: 'Usually replies in a few minutes', humanTag: 'Human agent', close: 'Close',
      placeholder: 'Type your question…', send: 'Send', online: 'Chat with us',
      aiLabel: '[AI Assistant]', history: 'We have synced your chat history, no need to repeat.',
      humanDone: 'Your message reached our agent, please hold on…', humanOnline: 'Agent · Online', sessionClosed: 'This conversation is closed. Send a new message to start a new conversation.',
      humanPrefix: 'Agent · ', handoff: 'Transferred to human · Reason: ',
      handoffTail: ' (history synced, please wait)',
      fail: 'Sorry, service is temporarily unavailable. Please try again.', netfail: 'Network error, please retry.'
    },
    ru: {
      onlineAgent: 'Поддержка', greeting: 'Здравствуйте! Чем можем помочь?',
      title: 'Обычно отвечаем за пару минут', humanTag: 'Оператор', close: 'Закрыть',
      placeholder: 'Напишите ваш вопрос…', send: 'Отправить', online: 'Начать чат',
      aiLabel: '[ИИ-помощник]', history: 'История диалога загружена — повторять не нужно.',
      humanDone: 'Оператор получил сообщение, пожалуйста, подождите…', humanOnline: 'Оператор · Онлайн', sessionClosed: 'Диалог завершён. Отправьте новое сообщение, чтобы начать новый диалог.',
      humanPrefix: 'Оператор · ', handoff: 'Передано оператору · Причина: ',
      handoffTail: ' (история загружена, подождите)',
      fail: 'Извините, сервис временно недоступен. Попробуйте позже.', netfail: 'Ошибка сети, попробуйте ещё раз.'
    }
  };
  function L(key) { return UI[LANG][key]; }

  var CFG = {
    name: L('onlineAgent'), greeting: L('greeting'),
    logo_url: '', agent_name: L('onlineAgent'), agent_title: L('title'),
    theme_color: '#5b8cff', widget_position: 'right',
    show_ai_label: true
  };

  function shade(hex, amt) {
    var n = parseInt(hex.slice(1), 16);
    var r = Math.max(0, Math.min(255, (n >> 16) + amt));
    var g = Math.max(0, Math.min(255, ((n >> 8) & 255) + amt));
    var b = Math.max(0, Math.min(255, (n & 255) + amt));
    return '#' + ((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1);
  }
  function avatarHTML(size) {
    return /^data:image\/(png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]+$/.test(CFG.logo_url)
      ? '<img src="' + CFG.logo_url + '" style="width:' + size + 'px;height:' + size +
        'px;border-radius:50%;object-fit:cover;display:block">'
      : '<span style="font-size:' + Math.round(size * 0.5) + 'px">💬</span>';
  }

  var css = document.createElement('style');
  css.id = 'cs-style';
  document.head.appendChild(css);

  var wrap = document.createElement('div');
  wrap.id = 'cs-wrap';
  wrap.innerHTML =
    '<div id="cs-panel">' +
      '<div id="cs-head">' +
        '<div id="cs-avatar"></div>' +
        '<div style="flex:1;min-width:0">' +
          '<b id="cs-agent"></b><span id="cs-title"></span>' +
        '</div>' +
        '<button id="cs-human-tag" title="' + L('humanTag') + '">' + L('humanTag') + '</button>' +
        '<button id="cs-close" title="' + L('close') + '" style="border:none;background:transparent;color:#fff;font-size:20px;line-height:1;cursor:pointer">×</button>' +
      '</div>' +
      '<div id="cs-msg"></div>' +
      '<div id="cs-input"><input id="cs-text" placeholder="' + L('placeholder') + '" maxlength="300">' +
      '<button id="cs-send">' + L('send') + '</button></div>' +
    '</div>' +
    '<button id="cs-btn" title="' + L('online') + '"></button>';
  document.body.appendChild(wrap);

  var panel = document.getElementById('cs-panel');
  var btn = document.getElementById('cs-btn');
  var msgBox = document.getElementById('cs-msg');
  var text = document.getElementById('cs-text');
  var sendBtn = document.getElementById('cs-send');
  var titleEl = document.getElementById('cs-title');

  function applyBrand() {
    var c = CFG.theme_color || '#5b8cff';
    var side = CFG.widget_position === 'left' ? 'left:22px' : 'right:22px';
    css.textContent = [
      '#cs-wrap{position:fixed;bottom:22px;' + side + ';z-index:99999;font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;font-size:14px;display:flex;flex-direction:column;align-items:flex-end}',
      '#cs-wrap{--cs-color:' + c + ';--cs-dark:' + shade(c, -30) + '}',
      '#cs-btn{width:58px;height:58px;border-radius:50%;border:3px solid #fff;cursor:pointer;',
        'display:flex;align-items:center;justify-content:center;overflow:hidden;color:#fff;font-size:24px;',
        'background:linear-gradient(135deg,var(--cs-color),var(--cs-dark));box-shadow:0 8px 26px ' + c + '80}',
      '#cs-panel{display:none;width:340px;height:460px;background:#fff;border-radius:16px;',
        'box-shadow:0 12px 40px rgba(0,0,0,.22);overflow:hidden;flex-direction:column;margin-bottom:12px;',
        'border:1px solid #e8ecf4;order:-1}',
      '#cs-head{padding:14px;background:linear-gradient(135deg,var(--cs-color),var(--cs-dark));',
        'color:#fff;display:flex;align-items:center;gap:10px;flex-shrink:0}',
      '#cs-head b{font-size:15px;display:block}',
      '#cs-head span{display:block;font-size:11px;opacity:.85;margin-top:2px}',
      '#cs-human-tag{flex-shrink:0;border:1px solid rgba(255,255,255,.75);background:rgba(255,255,255,.14);',
        'color:#fff;font-size:11px;font-weight:600;padding:5px 9px;border-radius:14px;cursor:pointer;',
        'white-space:nowrap;transition:.15s}',
      '#cs-human-tag:hover{background:#fff;color:var(--cs-color)}',
      '#cs-msg .m.human{background:#fff8ec;border:1px solid #ffd89b;color:#6b4a12;border-bottom-left-radius:3px}',
      '#cs-msg .m.human::before{content:var(--cs-human-prefix,"人工客服 · ");font-weight:700;color:#b87400}',
      '#cs-msg .sys{max-width:92%;align-self:center;text-align:center;background:rgba(91,140,255,.08);',
        'color:#5b6b85;font-size:11px;padding:7px 11px;border-radius:9px;margin-bottom:10px;',
        'border:1px dashed rgba(91,140,255,.3)}',
      '#cs-avatar{width:38px;height:38px;border-radius:50%;background:#fff;display:flex;',
        'align-items:center;justify-content:center;flex-shrink:0;overflow:hidden}',
      '#cs-msg{flex:1;overflow-y:auto;padding:14px;background:#f7f9fc;display:flex;flex-direction:column}',
      '#cs-msg .m{max-width:82%;padding:9px 12px;border-radius:12px;margin-bottom:10px;line-height:1.6;word-break:break-word}',
      '#cs-msg .bot{background:#fff;border:1px solid #e8ecf4;color:#222;border-bottom-left-radius:3px}',
      '#cs-msg .me{background:var(--cs-color);color:#fff;margin-left:auto;border-bottom-right-radius:3px}',
      '#cs-input{display:flex;border-top:1px solid #e8ecf4;background:#fff;flex-shrink:0}',
      '#cs-input input{flex:1;border:none;outline:none;padding:12px;font-size:14px;min-width:0;color:#222}',
      '#cs-input button{border:none;background:var(--cs-color);color:#fff;padding:0 18px;cursor:pointer;font-weight:600}',
      '#cs-input button:disabled{opacity:.5;cursor:not-allowed}',
      // 手机浏览器：面板铺满可用宽度、高度随屏幕；输入框 16px 防 iOS 聚焦缩放
      '@media(max-width:520px){' +
        '#cs-wrap{bottom:12px;' + (CFG.widget_position === 'left' ? 'left:12px' : 'right:12px') + '}' +
        '#cs-panel{width:calc(100vw - 24px);height:min(70vh,520px);border-radius:14px}' +
        '#cs-btn{width:52px;height:52px}' +
        '#cs-input input{font-size:16px;padding:12px 10px}' +
        '#cs-input button{padding:0 16px}' +
        '#cs-msg{padding:12px}' +
      '}'
    ].join('');

    btn.innerHTML = avatarHTML(58);
    document.getElementById('cs-avatar').innerHTML = avatarHTML(38);
    document.getElementById('cs-agent').textContent = CFG.agent_name;
    titleEl.textContent = CFG.agent_title;
    wrap.style.setProperty('--cs-human-prefix', '"' + L('humanPrefix') + '"');
    if (CFG.widget_position === 'left') wrap.style.alignItems = 'flex-start';
  }

  function addMsg(role, content) {
    var d = document.createElement('div');
    d.className = 'm ' + role;
    d.textContent = content;
    msgBox.appendChild(d);
    msgBox.scrollTop = msgBox.scrollHeight;
  }

  function greetingText() {
    var base = CFG.greeting || L('greeting');
    // 非中文界面、且服务端给的是内置中文默认欢迎语时，换成对应语言欢迎语；
    // 卖家自定义过的欢迎语一律保留，尊重卖家话术。
    if (LANG !== 'zh' && base === '您好！有什么可以帮您？') base = L('greeting');
    // 合规：默认明示 AI 身份（《AI生成合成内容标识办法》要求）。
    // 卖家可在后台关闭欢迎语前缀；关闭后由卖家自行承担标识合规责任。
    return (CFG.show_ai_label === false ? '' : L('aiLabel')) + base;
  }
  function open() {
    if (panel.style.display === 'flex') { panel.style.display = 'none'; return; }
    panel.style.display = 'flex';
    if (VISITOR && SESSION) startPolling();
    if (!msgBox.children.length) {
      addMsg('bot', greetingText());
      addMsg('sys', L('history'));
    }
  }
  btn.onclick = open;
  document.getElementById('cs-close').onclick = function () { panel.style.display = 'none'; };
  document.getElementById('cs-human-tag').onclick = function () {
    // 转人工关键词必须用中文发给服务端（后端 handoff_reason 按中文识别）
    text.value = '转人工';
    send();
  };

  function endConversation() {
    if (!closedNotified) addMsg('sys', L('sessionClosed'));
    closedNotified = true;
    humanMode = false;
    titleEl.textContent = CFG.agent_name || L('onlineAgent');
    pollEpoch++;
    clearInterval(pollTimer);
    pollTimer = null;
    VISITOR = ''; SESSION = ''; lastPollId = 0;
    try { localStorage.removeItem(storageKey); } catch (_) {}
  }

  // 已开始咨询则轮询：即使最初由 AI 接待，也能收到坐席主动回复与结案。
  // 只在面板可见时请求；同一时刻至多一个轮询，避免旧响应覆盖新会话。
  function startPolling() {
    if (pollTimer || !VISITOR || !SESSION) return;
    async function poll() {
      if (pollBusy || sendBtn.disabled || panel.style.display === 'none' || !VISITOR || !SESSION) return;
      var epoch = pollEpoch;
      pollBusy = true;
      try {
        var r = await fetch(API + '/api/widget/poll?key=' + encodeURIComponent(KEY) +
            '&visitor_id=' + encodeURIComponent(VISITOR) +
            '&channel=' + encodeURIComponent(CHANNEL) +
            '&since=' + lastPollId, { cache: 'no-store', headers:{'X-Widget-Session': SESSION} });
        if (epoch !== pollEpoch) return;
        if (r.status === 401) {
          clearInterval(pollTimer); pollTimer = null;
          VISITOR=''; SESSION=''; lastPollId=0; humanMode=false;
          try {localStorage.removeItem(storageKey)} catch (_) {}
          return;
        }
        if (!r.ok) return;
        var d = await r.json();
        if (epoch !== pollEpoch) return;
        (d.messages || []).forEach(function (m) {
          if (m.id > lastPollId) {addMsg('human', m.content);lastPollId = m.id;}
        });
        // Drain a full batch before displaying the terminal marker.
        if (d.status === 'closed' && (d.messages || []).length < 50) {endConversation();return;}
        if (d.status === 'human') {
          humanMode = true; titleEl.textContent = L('humanOnline');
        }
      } catch (_) { /* 网络故障时下轮重试 */ }
      finally {pollBusy = false;}
    }
    poll();
    pollTimer = setInterval(poll, 3000);
  }

  async function send() {
    var value = text.value.trim();
    if (!value || sendBtn.disabled) return;
    sendBtn.disabled=true;
    pollEpoch++;
    closedNotified=false;
    try { await ensureSession(); } catch (_) { addMsg('sys',L('fail')); sendBtn.disabled=false; return; }
    addMsg('me', value);
    text.value = '';
    sendBtn.disabled = true;
    fetch(API + '/api/widget/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          key: KEY, message: value, visitor_id: VISITOR, session_token: SESSION, channel: CHANNEL
        })
      })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, status:r.status, d: d }; }); })
      .then(function (res) {
        if (!res.ok) { if (res.status === 401) {VISITOR=''; SESSION=''; try{localStorage.removeItem(storageKey)}catch(_){} } text.value=value; addMsg('bot', res.d.answer || L('fail')); return; }
        // 人工已接管的追问：不显示 bot 气泡（否则会闪一条带 AI 标识的话术），
        // 只提示等待真人，并继续轮询人工回复。
        if (res.d.conversation_closed) {endConversation();return;}
        if (res.d.waiting_human) {
          humanMode=true;titleEl.textContent=L('humanOnline');
          addMsg('sys', L('humanDone'));
          startPolling();
          return;
        }
        addMsg('bot', res.d.answer);
        if (res.d.handoff) {
          humanMode=true;titleEl.textContent=L('humanOnline');
          var reason = res.d.reason || '';
          addMsg('sys', L('handoff') + reason + L('handoffTail'));
        }
        startPolling();
      })
      .catch(function () { text.value=value; addMsg('bot', L('netfail')); })
      .finally(function () { sendBtn.disabled = false; text.focus(); });
  }
  sendBtn.onclick = send;
  text.onkeydown = function (e) { if (e.key === 'Enter' && !e.isComposing) send(); };

  // 先渲染默认外观，再拉取品牌配置覆盖 —— 挂件永远即时可见
  applyBrand();
  fetch(API + '/api/widget/config?key=' + encodeURIComponent(KEY))
    .then(function (r) { return r.json(); })
    .then(function (d) {
      // 逐字段兜底合并，服务端缺字段时也不显示 undefined
      for (var k in CFG) {
        if (Object.prototype.hasOwnProperty.call(d, k) && d[k] !== undefined && d[k] !== null) {
          CFG[k] = d[k];
        }
      }
      // 非中文界面：服务端仍是内置中文默认值时，切到对应语言；
      // 卖家自定义过的客服名/副标题保留原样（那是卖家的品牌信息）。
      if (LANG !== 'zh') {
        if (CFG.agent_name === '在线客服') CFG.agent_name = L('onlineAgent');
        if (CFG.agent_title === '通常几分钟内回复') CFG.agent_title = L('title');
      }
      applyBrand();
      // 欢迎语用最新配置替换，保留 AI 身份标识
      var first = msgBox.querySelector('.m.bot');
      if (first) first.textContent = greetingText();
    })
    .catch(function () { /* 配置拉取失败就用默认值，不影响咨询 */ });
})();
