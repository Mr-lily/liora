/* Liora 直播控制台前端：纯原生 JS，无构建依赖。 */
(() => {
  const $ = (id) => document.getElementById(id);
  const API = '/api/v1';
  let token = localStorage.getItem('ailive_token') || '';
  let ws = null;
  let wsTaskId = null;
  let state = { rooms: [], tasks: [], voices: [], scripts: [], picked: [], currentTask: null, cfg: null, tts: null };

  // ---------------------------------------------------------------- 手机控制模式（不改变 PC 播放与出声权）
  const mobileQuery = window.matchMedia('(pointer: coarse), (max-width: 760px)');
  const MOBILE_GUIDE_KEY = 'ailive_mobile_guide_seen';
  let isMobile = mobileQuery.matches;
  let mobileSound = false; // 每次打开手机控制台都默认只看不播，不恢复出声偏好。
  let viewerSupported = false;
  let mobileHealthVersion = 0;

  function updateMobileHints() {
    document.body.classList.toggle('is-mobile', isMobile);
    let guideSeen = false;
    try { guideSeen = localStorage.getItem(MOBILE_GUIDE_KEY) === '1'; } catch (e) {}
    if ($('mobileGuide')) $('mobileGuide').hidden = !isMobile || guideSeen;
    if ($('mobileSoundBox')) $('mobileSoundBox').hidden = !isMobile;
    if ($('mobileSound')) $('mobileSound').checked = mobileSound;
    if ($('mobileRoleHint')) {
      $('mobileRoleHint').hidden = !isMobile || viewerSupported;
      $('mobileRoleHint').textContent = '服务端未确认支持只看模式（viewer），当前按控制台模式（console）连接。即使本机不播，也可能影响现场出声端；请升级服务端后使用远程监看。';
    }
    const insecure = window.isSecureContext === false;
    const noDevices = !navigator.mediaDevices || typeof navigator.mediaDevices.enumerateDevices !== 'function';
    if ($('sinkSecurityHint')) {
      $('sinkSecurityHint').hidden = !isMobile || (!insecure && !noDevices);
      $('sinkSecurityHint').textContent = '当前环境无法完整使用输出设备枚举，需通过 HTTPS 打开；本机默认只看不播。';
    }
    if ($('listenSecurityHint')) {
      $('listenSecurityHint').hidden = !isMobile || !insecure;
      $('listenSecurityHint').textContent = '当前页面不是安全上下文：剪贴板、亮屏锁定和输出设备枚举可能不可用。建议使用 HTTPS；复制失败时请长按选中的链接复制，伴听时请手动保持亮屏。';
    }
  }

  async function probeMobileRole() {
    if (!isMobile) return;
    const version = ++mobileHealthVersion;
    let supported = false;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 5000);
    try {
      // /health 属于 main.py，不能走会加 /api/v1 前缀的 get()。
      const response = await fetch('/health', { signal: controller.signal });
      if (response.ok) {
        const health = await response.json();
        supported = Array.isArray(health.ws_roles) && health.ws_roles.includes('viewer');
      }
    } catch (e) { /* 探测失败按旧服务端降级，并显性警告。 */ }
    finally { clearTimeout(timeout); }
    if (version !== mobileHealthVersion || !isMobile) return;
    viewerSupported = supported;
    updateMobileHints();
  }

  function reconnectMobileSocket() {
    const t = state.currentTask;
    const taskId = wsTaskId || (t && (t.status === 'running' || t.status === 'paused') ? t.id : null);
    if (!token || !taskId) return;
    closeWs();
    connectWs(taskId);
  }

  // ---------------------------------------------------------------- 基础请求
  // 后端 422 的 detail 是数组（如 [{"loc":["query","name"],"msg":"Field required"}]）。
  // 直接 new Error(对象) 会得到 "[object Object]，排查不到是哪一项错，统一在这里展开。
  function apiErrorMessage(data, status) {
    const detail = data && data.detail;
    if (detail == null) return '请求失败 ' + status;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
      return detail.map((d) => {
        const loc = Array.isArray(d && d.loc) ? d.loc.join('.') : '';
        const msg = (d && d.msg) || JSON.stringify(d);
        return loc ? loc + ': ' + msg : msg;
      }).join('；');
    }
    return JSON.stringify(detail);
  }

  async function req(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (token) headers['Authorization'] = 'Bearer ' + token;
    if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
    const res = await fetch(API + path, Object.assign({}, opts, { headers }));
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = text; }
    if (!res.ok) {
      throw Object.assign(new Error(apiErrorMessage(data, res.status)), {status:res.status});
    }
    return data;
  }
  const get = (p) => req(p);
  const post = (p, body) => req(p, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) });
  const patch = (p, body) => req(p, { method: 'PATCH', body: JSON.stringify(body) });
  const del = (p) => req(p, { method: 'DELETE' });

  function toast(msg, isErr) {
    document.getElementById('deskToast')?.remove();
    const el = document.createElement('div'); el.id = 'deskToast'; el.setAttribute('role', isErr ? 'alert' : 'status');
    el.textContent = msg;
    el.style.cssText = 'position:fixed;left:50%;bottom:28px;transform:translateX(-50%);padding:10px 18px;border-radius:10px;z-index:99;font-size:13px;' +
      (isErr ? 'background:#ef4b5b;color:#fff' : 'background:#2a3550;color:#e6ebf5');
    if (isMobile) el.style.bottom = 'calc(76px + env(safe-area-inset-bottom))';
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 2400);
  }

  // ---------------------------------------------------------------- 异常上报
  // 浏览器里的失败原先只进 console，服务端看不到，事后无法复盘「这次为什么没播」。
  // 上报要克制：同一类错误 60 秒只报一次，整页最多 40 条，避免刷屏把服务端打满。
  const errReported = new Map();
  let errBudget = 40;
  function reportClientError(kind, message, detail, cmdId) {
    if (!token || errBudget <= 0) return;
    const key = kind + '|' + message;
    const now = Date.now();
    const last = errReported.get(key) || 0;
    if (now - last < 60000) return;
    errReported.set(key, now);
    errBudget--;
    const taskId = wsTaskId || (state.currentTask && state.currentTask.id) || null;
    const body = { kind: kind, message: String(message || '').slice(0, 500), detail: String(detail || '').slice(0, 2000), source: 'console', cmd_id: cmdId || '' };
    const path = taskId ? `/live/tasks/${taskId}/client-error` : '/client-errors';
    fetch(API + path, {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, token ? { Authorization: 'Bearer ' + token } : {}),
      body: JSON.stringify(body)
    }).catch(() => {});
  }

  // ---------------------------------------------------------------- 登录
  $('loginForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('loginErr').textContent = '';
    try {
      const r = await post('/auth/login', { phone: $('phone').value.trim(), password: $('password').value });
      token = r.access_token;
      localStorage.setItem('ailive_token', token);
      localStorage.setItem('ailive_name', r.nickname || '');
      await boot();
    } catch (err) {
      $('loginErr').textContent = err.message;
    }
  });

  $('btnLogout').addEventListener('click', () => {
    stopTaskPreview();
    token = '';
    localStorage.removeItem('ailive_token');
    closeWs(); localStorage.removeItem('ailive_name');
    $('app').hidden = true;
    // 丢弃上个账号的表单、订阅和在途读取。
    location.replace(location.pathname);
  });

  // ---------------------------------------------------------------- 启动
  async function boot() {
    try {
      const me = await get('/auth/me');
      $('who').textContent = me.nickname + '（' + me.phone + '）';
      state.owner = me.is_admin === true;
    } catch (e) {
      token = ''; localStorage.removeItem('ailive_token');
      $('login').hidden = false; $('app').hidden = true;
      return;
    }
    $('login').hidden = true;
    $('app').hidden = false;
    loadSinks(); pcRoute.check(); // 先静默恢复本机路由，不等待远端音色与任务接口。
    const problems = [];
    async function readPart(part, load) {
      try { await load(); }
      catch (_) { problems.push(part); }
    }
    await readPart('服务端配置', async () => { state.cfg = await get('/web/config'); });
    $('cfgBox').textContent = JSON.stringify(state.cfg, null, 2);
    const mockVoice = state.cfg?.tts_provider === 'mock';
    $('offlineAudioNote').hidden = !mockVoice;
    const owner = state.owner && state.cfg?.operator_config === true;
    $('llmAdmin').hidden = !owner;
    for (const el of [$('btnApplyVoice'), $('btnOrphans'), $('orphanSummary'), $('speedQuick'), $('speedQuickHint'), $('ttsInstruction').closest('.row'), $('ttsInstructionHint'), $('ttsSpeed').closest('details')]) el.hidden = !owner;
    $('cfgBox').closest('details').hidden = !owner;
    await readPart('直播间', loadRooms);
    await readPart('音色', loadVoices);
    await readPart('设备角色', probeMobileRole);
    await readPart('播报任务', loadTasks);
    if (!workspaceLoaded) { $('stageTitle').textContent = '暂时读不到任务'; $('stageHint').textContent = '请检查网络后点「刷新任务」，不要重复创建或开始。'; $('taskPill').textContent = '未确认'; $('taskAdvanced').hidden = true; $('btnCreateTask').disabled = true; }
    await readPart('话术', loadScripts);
    await readPart('异常提醒', loadAlerts);
    await readPart('默认音色', loadTtsVoices);
    if (state.owner && state.cfg?.operator_config === true) await readPart('模型设置', loadLlmSettings);
    if (problems.length) setDeskFeedback('暂时读不到：' + problems.join('、') + '。可先刷新任务；其他资料请刷新页面重试。', true);
    await loadCloneList();
  }

  // ------------------------------------------------------- 播报输出设备
  // 本地输出路由与直播伴侣的音频输入是两个环节；网页不能检测推流端电平或观众端声音。
  // 浏览器能力：HTMLMediaElement.setSinkId（Chrome/Edge 115+，需 https 或 localhost）。
  const SINK_KEY = 'ailive_sink_id';
  let sinkId = localStorage.getItem(SINK_KEY) || '';
  function sinkSupported() {
    return typeof HTMLMediaElement !== 'undefined' && typeof HTMLMediaElement.prototype.setSinkId === 'function';
  }
  function haltLocalRoute() {
    if (audioEl) audioEl.pause();
    cancelPlayback();
    taskPreviewConsent = false;
    stopTaskPreview('本机输出已变动，试听已停止。');
    ++previewTicket;
    const preview = $('ttsPreviewAudio');
    if (preview.hasAttribute('src') || $('ttsPreviewMsg').textContent === '合成中…') $('ttsPreviewMsg').textContent = '本机输出已变动，当前试听已停止。';
    preview.pause(); preview.removeAttribute('src'); preview.style.display = 'none';
  }
  function renderPcRoute() {
    const s = pcRoute.snapshot(), enabled = s.mode !== 'off';
    const select = $('audioSink');
    if (select.options.length) select.value = s.mode === 'device' ? s.id : s.mode === 'app' ? '' : sinkId;
    if (enabled) $('audioSinkHint').textContent = s.mode === 'device'
      ? (s.good ? '上方是本页实际绑定的输出。要换设备，请选择后点「应用」。' : '仅列出浏览器可见的设备；当前能否开始播报见下方状态。')
      : '按应用采集时由直播伴侣选择浏览器来源，本页不绑定专用端点。';
    else if (select.options.length) $('audioSinkHint').textContent = '按上方选择输出；只有直播伴侣能确认其采集电平。';
    $('pcRouteStatus').textContent = pcRoute.message();
    $('deskRouteStatus').textContent = enabled ? pcRoute.message() : '网页有声 → 直播伴侣系统音频有电平 → 另机能听见';
    $('btnRouteOff').hidden = !enabled;
    $('btnRoutePaired').hidden = !enabled || !s.good || s.paired;
    $('pcRouteNext').textContent = !enabled ? '有独立输出可自动绑定；不确定时不会猜选普通扬声器或远控设备。' :
      s.mode === 'app' ? '若此版伴侣支持应用音频，选只用于 Liora 的浏览器作为 AI 来源，真人麦克风另选。戴耳机，关掉重复的桌面音频采集。分别试听、说话，并检查其他应用不进这一路。本模式每次重开页面需重新确认。' :
      '在直播伴侣将 AI 来源设为此专用输出的采集通道，另选你的实体麦克风。试听和说话时应分别只有对应电平动；不要同时采集桌面或开启麦克风监听。网页只认本地输出，不能验证伴侣或观众。';
  }
  const pcRoute = window.LioraPcRoute.create({
    storage: localStorage, secure: () => window.isSecureContext === true, canBind: sinkSupported,
    media: () => navigator.mediaDevices, probe: () => new Audio(), onStop: haltLocalRoute, onChange: renderPcRoute
  });

  // 必须在 play() 之前切，否则头几十毫秒会从默认设备漏出去。
  // 显式选择过的端点失效时，不播当前句，尤其不能悄悄改回扬声器。
  async function applySink(el, preview = false) {
    if (pcRoute.snapshot().mode !== 'off') return pcRoute.bind(el, preview);
    if (!sinkId && !el.sinkId) return;
    if (!sinkSupported()) throw new Error('无法绑定已指定输出，请重新设置。');
    await el.setSinkId(sinkId);
    if (el.sinkId !== sinkId) throw new Error('本机输出没有绑定成功。');
  }

  async function loadSinks() {
    const sel = $('audioSink');
    if (!sel) return;
    const hint = $('audioSinkHint');
    if (!sinkSupported()) {
      sel.innerHTML = '<option value="">当前浏览器不支持指定输出设备</option>';
      sel.disabled = true;
      hint.textContent = '此浏览器不能指定输出。建议通过 HTTPS 或 localhost 打开；已启用专用输出时不会降级到默认扬声器。';
      return;
    }
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.enumerateDevices !== 'function') {
      sel.innerHTML = '<option value="">系统默认输出（无法枚举设备）</option>';
      sel.disabled = true;
      hint.textContent = '当前环境无法读取输出设备。请通过 HTTPS 或 localhost 打开后重新扫描。';
      updateMobileHints();
      return;
    }
    sel.disabled = false;
    let devices = [];
    try { devices = await navigator.mediaDevices.enumerateDevices(); }
    catch (e) { hint.textContent = '读取输出设备失败：' + e.message; return; }
    const outs = devices.filter((d) => d.kind === 'audiooutput');
    // 未授权麦克风时 Chrome 会隐藏设备名（label 为空），这时只能靠 deviceId 区分，
    // 所以下面猜不出名字就按序编号，并在 hint 里告诉用户怎么拿到真名。
    sel.innerHTML = '<option value="">系统默认输出</option>' + outs.map((d, i) =>
      `<option value="${esc(d.deviceId)}">${esc(d.label || ('输出设备 ' + (i + 1)))}</option>`).join('');
    const activeRoute = pcRoute.snapshot();
    sel.value = activeRoute.mode === 'device' ? activeRoute.id : activeRoute.mode === 'app' ? '' : sinkId;
    if (activeRoute.mode !== 'off') { renderPcRoute(); return; }
    if (!outs.length) {
      hint.textContent = '浏览器没有列出设备，不能据此设置专用输出。仍需在直播伴侣中检查该音频源。';
    } else if (outs.length === 1) {
      hint.textContent = `当前只发现一个输出设备。先查看直播伴侣能否采集该应用或这一路系统音频。`;
    } else {
      hint.textContent = `发现 ${outs.length} 个本机输出设备。请选择直播伴侣实际采集的那一路，再检查其混音器电平。`;
    }
  }

  async function saveSink() {
    const sel = $('audioSink');
    const v = sel.value || '';
    if (pcRoute.snapshot().mode !== 'off') {
      if (!v) { $('pcRouteStatus').textContent = '要恢复默认输出，请明确点「退出分路」。'; return; }
      if (!window.confirm('只为本页使用所选非默认输出？你仍需核对直播伴侣的输入和真人麦克风。')) return;
      await pcRoute.configure(v); return;
    }
    // 切之前先真调一次 setSinkId：存下去但切不动等于没配，用户会以为已经隔离了。
    if (v && sinkSupported()) {
      try {
        const probe = new Audio();
        await probe.setSinkId(v);
      } catch (e) {
        $('audioSinkHint').textContent = '这个设备切不过去：' + ((e && e.message) || '未知错误');
        return;
      }
    }
    haltLocalRoute();
    sinkId = v;
    localStorage.setItem(SINK_KEY, v);
    $('audioSinkHint').textContent = v
      ? '已选定浏览器输出。请确认直播伴侣中对应音频源有电平，再用另机听直播。'
      : '已恢复系统默认输出。这不是推流成功的回执，请到直播伴侣核对音频源。';
  }

  // ---------------------------------------------------------------- 音色
  // 音色存库（app_settings），改完 3 秒内生效，不用改 .env 重启。
  // 但已预合成的音频是按旧音色存的，换音色后要重新预合才会用新声音——
  // 界面必须说清这点，否则用户会以为「换了没用」。
  async function loadTtsVoices() {
    let info;
    try { info = await get('/tts/voices'); }
    catch (e) { $('ttsVoiceHint').textContent = '读取音色失败：' + e.message; return; }
    state.tts = info;
    const list = info.voices || [];
    const groups = new Map();
    for (const v of list) {
      const group = v.group || '内置音色';
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(`<option value="${esc(v.id)}">${esc(v.name)}</option>`);
    }
    $('ttsVoice').innerHTML = Array.from(groups, ([g, opts]) =>
      `<optgroup label="${esc(g)}">${opts.join('')}</optgroup>`).join('') || '<option value="">暂无可选音色</option>';
    if (info.current && list.some((v) => v.id === info.current)) $('ttsVoice').value = info.current;
    const o = info.overrides || {};
    $('ttsSpeed').value = o.tts_speed || '';
    $('ttsVolume').value = o.tts_volume || '';
    $('ttsPitch').value = o.tts_pitch || '';
    $('ttsDeessGain').value = o.tts_deess_gain_db || '';
    $('ttsLeadTrim').value = o.tts_lead_trim_db || '';
    // 快捷语速按钮高亮：没覆盖过时按 1.0× 算（与 .env 默认一致）。
    const curSpeed = parseFloat(o.tts_speed || '1');
    document.querySelectorAll('#speedQuick .speed-btn').forEach((b) => {
      b.classList.toggle('primary', parseFloat(b.dataset.speed) === curSpeed);
    });
    const bits = [`服务商 ${info.provider || '-'}`, `模型 ${info.model || '-'}`];
    bits.push(o.tts_voice ? `音色已覆盖（.env 默认 ${info.env_default || '-'}）` : `音色用 .env 默认 ${info.env_default || '-'}`);
    if (o.tts_deess_gain_db) bits.push(`齿音抑制 ${o.tts_deess_gain_db}dB`);
    if (o.tts_lead_trim_db) bits.push(`气声裁切 ${o.tts_lead_trim_db}dB`);
    if (o.tts_instruction) bits.push('已设语气指令');
    bits.push('试听不会保存。带 Flash 标记的音色使用 Flash 模型，权限及费用以服务商为准；直播失败时按原备用声音策略处理。');
    $('ttsVoiceHint').textContent = bits.join(' · ');
    $('ttsInstruction').value = o.tts_instruction || '';
    // 有指令时提示它是自然度的主要抓手，空着时提示可以先留空试听。
    $('ttsInstructionHint').textContent = o.tts_instruction
      ? '当前生效的语气指令；改完点「应用」立即对下一句生效。'
      : '复刻音色的自然度主要靠这句指令拉起：写明语种、语气、语速和场景，比只换音色效果明显。留空则按参考音频的默认语气念。';
  }

  async function applyTtsVoice() {
    if ((state.tts?.voices || []).some((v) => v.id === $('ttsVoice').value && v.note === '克隆')) {
      $('ttsPreviewMsg').textContent = '这是你的私人音色。可直接试听；要用于直播，请在任务里选为主播或助播。';
      return;
    }
    const body = { tts_voice: $('ttsVoice').value || '' };
    const speed = $('ttsSpeed').value.trim();
    const volume = $('ttsVolume').value.trim();
    const pitch = $('ttsPitch').value.trim();
    if (speed) body.tts_speed = speed;
    if (volume) body.tts_volume = volume;
    if (pitch) body.tts_pitch = pitch;
    // 抑制强度必须显式提交（含空串）：空串表示清除覆盖回到服务端默认值。
    // 若像其它项那样"有值才发"，用户把强度改回「服务端默认」时旧覆盖会一直留着。
    body.tts_deess_gain_db = $('ttsDeessGain').value;
    // 同理必须显式提交：空串 = 清除覆盖回到 -32dB 默认。
    body.tts_lead_trim_db = $('ttsLeadTrim').value;
    // 语气指令同理：空串 = 清除覆盖，回到 .env 默认（通常是空）。
    body.tts_instruction = $('ttsInstruction').value.trim();
    try {
      const r = await post('/tts/settings', body);
      $('ttsPreviewMsg').textContent = '已保存：' + (r.changed || []).join('、') + '。' + (r.note || '');
      await loadTtsVoices();
    } catch (e) {
      $('ttsPreviewMsg').textContent = '保存失败：' + e.message;
    }
  }

  // 快捷语速按钮：点一下立即保存到服务端（复用 /tts/settings），
  // 省得用户每次都展开「语音参数微调」去改输入框再点应用。
  async function quickSetSpeed(btn) {
    const speed = btn.dataset.speed;
    $('ttsSpeed').value = speed === '1' ? '' : speed;   // 1.0 用空串清除覆盖，回到 .env 默认
    $('speedQuickHint').textContent = '保存中…';
    try {
      const r = await post('/tts/settings', { tts_speed: $('ttsSpeed').value });
      document.querySelectorAll('#speedQuick .speed-btn').forEach((b) => {
        b.classList.toggle('primary', b === btn);
      });
      $('speedQuickHint').textContent = '已设为 ' + speed + '×，下一句起生效';
    } catch (e) {
      $('speedQuickHint').textContent = '保存失败：' + e.message;
    }
  }

  // 试听：直接调合成接口拿一条音频，不经过任务与队列，
  // 这样换音色后可以先听一句再决定要不要重新预合。
  let previewTicket = 0;
  async function previewTts() {
    if (pcRoute.snapshot().mode !== 'off' && ['running','paused'].includes(state.currentTask?.status) &&
        !window.confirm('这句试听会发送到 AI 输出，直播伴侣可能正在采集。确定试听？')) return;
    stopTaskPreview();
    const ticket = ++previewTicket;
    if (state.tts?.provider === 'mock' || state.cfg?.tts_provider === 'mock') { $('ttsPreviewMsg').textContent = '当前是静音测试模式。请先在服务端配置语音服务，再比较真实音色。'; return; }
    const text = '欢迎来到直播间，你正在试听这个声音。';
    const audio = $('ttsPreviewAudio');
    $('ttsPreviewMsg').textContent = '合成中…';
    try {
      audio.pause();
      audio.removeAttribute('src');
      audio.style.display = 'none';
      const choice = (state.tts?.voices || []).find((v) => v.id === $('ttsVoice').value);
      if (!choice?.voice_id) throw new Error('请刷新并选择当前服务端的音色');
      await applySink(audio, true);
      if (ticket !== previewTicket) return;
      const r = await post('/audio/synthesize?preview=true&voice_id=' + encodeURIComponent(choice.voice_id) + '&text=' + encodeURIComponent(text), null);
      if (ticket !== previewTicket) return;
      await applySink(audio, true);
      if (ticket !== previewTicket) return;
      audio.src = normUrl(r.url);
      audio.style.display = 'block';
      await audio.play();
      if (ticket !== previewTicket) return;
      $('ttsPreviewMsg').textContent = `时长 ${(r.duration_ms / 1000).toFixed(2)} 秒${r.cached ? '（命中缓存）' : ''}`;
    } catch (e) {
      if (ticket === previewTicket) $('ttsPreviewMsg').textContent = '试听没有开始：' + e.message;
    }
  }

  // ---------------------------------------------------------------- 音色克隆
  // 克隆由当前账号的自建服务端处理；不在网页伪造审核成功。
  const CloneAdapter = {
    list: async () => (await get('/voice/list')).filter(v => v.is_cloned),
    async create({name, file}) {
      const form = new FormData();
      form.append('file', file);
      const res = await fetch(API + '/voice/clone?name=' + encodeURIComponent(name), {
        method:'POST', headers:{Authorization:'Bearer ' + token}, body:form});
      const data = await res.json();
      if (!res.ok) throw new Error(apiErrorMessage(data, res.status));
      return data;
    },
    refresh: id => post('/voice/' + id + '/refresh'),
    remove: id => del('/voice/' + id),
  };

  // 浏览器侧尽力校验：后缀/大小必查；时长与采样率用 decodeAudioData 读，
  // 解码不了就不硬拦（少见编码），只提示，交给服务端 ffprobe 兜底。
  async function probeAudioFile(file) {
    const ext = (file.name.split('.').pop() || '').toLowerCase();
    if (!['wav', 'mp3', 'm4a', 'mp4'].includes(ext)) {
      return { ok: false, error: '仅支持 WAV / MP3 / M4A 格式' };
    }
    if (file.size > 8 * 1024 * 1024) return { ok: false, error: '文件超过 8MB 上限' };
    const info = { duration: null, sampleRate: null, warn: '' };
    try {
      const AB = window.AudioContext || window.webkitAudioContext;
      if (AB) {
        const ctx = new AB();
        const buf = await ctx.decodeAudioData(await file.arrayBuffer());
        info.duration = buf.duration;
        info.sampleRate = buf.sampleRate;
        ctx.close().catch(() => {});
      }
    } catch (e) {
      info.warn = '浏览器无法解析该音频，时长与采样率由服务端校验';
    }
    if (info.duration != null) {
      if (info.duration > 60) return Object.assign({}, info, { ok: false, error: `音频 ${info.duration.toFixed(1)} 秒，超过 60 秒上限` });
      if (info.duration < 5) return Object.assign({}, info, { ok: false, error: `音频只有 ${info.duration.toFixed(1)} 秒，建议 10–20 秒清晰人声` });
    }
    if (info.sampleRate != null && info.sampleRate < 16000) {
      return Object.assign({}, info, { ok: false, error: `采样率 ${info.sampleRate}Hz，低于 16kHz 要求` });
    }
    return Object.assign({}, info, { ok: true });
  }

  const cloneStatusText = (s) => ({ pending: '审核中', ready: '可用', failed: '失败' })[s] || s || '未知';

  function cloneBusy(busy) {
    ['btnClone', 'btnCloneRefresh', 'btnCloneDelete'].forEach((id) => { $(id).disabled = busy; });
  }

  function updateCloneStatus() {
    const sel = $('cloneList');
    let items = [];
    try { items = JSON.parse(sel.dataset.items || '[]') || []; } catch (e) { items = []; }
    const v = items.find((x) => String(x.id) === String(sel.value));
    const badge = $('cloneStatusBadge');
    if (!v) { badge.textContent = '—'; badge.className = 'hint'; return; }
    badge.textContent = cloneStatusText(v.status) + '（' + v.status + '）';
    badge.className = v.status === 'ready' ? 'ok' : (v.status === 'failed' ? 'err' : 'hint');
  }

  async function loadCloneList() {
    const sel = $('cloneList');
    try {
      const cloned = await CloneAdapter.list();
      sel.dataset.items = JSON.stringify(cloned);
      sel.innerHTML = cloned.length
        ? cloned.map((v) => `<option value="${v.id}">${esc(v.name)} · ${cloneStatusText(v.status)}</option>`).join('')
        : '<option value="">（还没有克隆音色）</option>';
      updateCloneStatus();
      // 音色下拉属于既有接口，失败时只影响任务选择，不能拖垮克隆卡片交互。
      try { await loadVoices(); } catch (e) { /* 忽略：克隆交互不依赖音色下拉 */ }
    } catch (e) {
      $('cloneMsg').textContent = '读取克隆音色失败：' + e.message;
    }
  }

  async function createClone() {
    const name = $('cloneName').value.trim();
    const file = $('cloneFile').files[0];
    if (!$('cloneConsent').checked) { $('cloneMsg').textContent = '请先确认声音授权。'; return; }
    if (!name) { $('cloneMsg').textContent = '请先填写音色名称'; return; }
    if (!file) { $('cloneMsg').textContent = '请先选择参考音频文件'; return; }
    $('cloneMsg').textContent = '正在检查音频…';
    const probe = await probeAudioFile(file);
    if (!probe.ok) { $('cloneMsg').textContent = '音频校验失败：' + probe.error; return; }
    cloneBusy(true);
    $('cloneMsg').textContent = '正在上传并创建（审核需一点时间）…';
    try {
      const data = await CloneAdapter.create({
        name: name,
        file: file,
        audioInfo: { duration: probe.duration, sampleRate: probe.sampleRate },
      });
      $('cloneName').value = '';
      $('cloneFile').value = ''; $('cloneConsent').checked=false;
      const tip = probe.warn ? '；' + probe.warn : '';
      $('cloneMsg').textContent = `已创建「${data.name}」，状态 ${cloneStatusText(data.status)}（${data.status}）。请稍后点「刷新状态」。` + tip;
      await loadCloneList();
    } catch (e) {
      $('cloneMsg').textContent = '创建失败：' + e.message;
    } finally {
      cloneBusy(false);
    }
  }

  async function refreshClone() {
    const id = $('cloneList').value;
    if (!id) { $('cloneMsg').textContent = '请先选择一个克隆音色'; return; }
    cloneBusy(true);
    $('cloneMsg').textContent = '正在查询审核状态…';
    try {
      const v = await CloneAdapter.refresh(id);
      $('cloneMsg').textContent = `「${v.name}」状态：${cloneStatusText(v.status)}（${v.status}）` +
        (v.status === 'ready' ? '，已可用于播报' : (v.status === 'failed' ? '，审核未通过，请删除后换音频重试' : '，请稍后再查'));
      await loadCloneList();
    } catch (e) {
      $('cloneMsg').textContent = '刷新失败：' + e.message;
    } finally {
      cloneBusy(false);
    }
  }

  async function deleteClone() {
    const id = $('cloneList').value;
    if (!id) { $('cloneMsg').textContent = '请先选择一个克隆音色'; return; }
    cloneBusy(true);
    $('cloneMsg').textContent = '正在删除…';
    try {
      await CloneAdapter.remove(id);
      $('cloneMsg').textContent = '已删除' + '（以服务端确认为准）' + '。';
      await loadCloneList();
    } catch (e) {
      $('cloneMsg').textContent = '删除失败：' + e.message;
    } finally {
      cloneBusy(false);
    }
  }

  // 备播试听只有一个可取消的播放器，不写任务、不抢播报权。每次显式点击才合成。
  const taskVoiceRows = ['task','newTask'].flatMap(prefix => ['Anchor','Assistant'].map((role,i) => ({
    id:prefix+role+'Voice', prefix, role:i ? '助播' : '主播'
  }))).filter(row => $(row.id)); // 旧缓存 HTML 没有新建音色栏，仍可正常开工。
  const voiceSample = '欢迎来到直播间，今天由我为大家介绍。';
  let taskPreview = null, taskPreviewConsent = false;
  const hasUnsafeTask = tasks => !Array.isArray(tasks) || tasks.some(t => !['idle','stopped'].includes(t?.status));
  function previewBlock() {
    if (!workspaceLoaded || commandBusy || createBusy) return '请等任务状态确认后再试听。';
    if (hasUnsafeTask(state.tasks) || (state.currentTask && hasUnsafeTask([state.currentTask])) || activePlayback || draining)
      return '有任务正在播报、已暂停或状态未确认。请在备播时试听。';
    if ((isMobile && !mobileSound) || !$('playVoice').checked) return '本页未启用本机出声，不能试听。';
    return '';
  }
  function stopTaskPreview(message = '') {
    const p = taskPreview;
    if (!p) return;
    taskPreview = null;
    p.controller.abort(); clearTimeout(p.timeout); clearInterval(p.watch);
    p.audio.onended = p.audio.onerror = null;
    p.audio.pause(); p.audio.removeAttribute('src'); p.audio.load();
    $(p.row.prefix+'VoiceStatus').textContent = message;
    renderTaskPreviews();
  }
  function renderTaskPreviews() {
    const block = previewBlock();
    if (block) taskPreviewConsent = false;
    if (taskPreview && (block || $(taskPreview.row.id).value !== taskPreview.selected)) {
      stopTaskPreview(block || '音色已切换，原试听已停止。'); return;
    }
    for (const row of taskVoiceRows) {
      const select = $(row.id), button = $(row.id+'Preview');
      if (!button) continue;
      const current = taskPreview?.row === row;
      const old = select.selectedOptions?.[0]?.dataset.savedOnly === 'true';
      button.disabled = !current && (!!block || old || !select.options.length);
      button.textContent = current ? '停止' : old ? '不可试听' : '试听';
      button.title = current ? '停止本次试听' : old ? '旧版音色已不在可用目录，请另选。' : block;
      button.setAttribute('aria-label',(current ? '停止试听' : '试听')+row.role+'音色');
      $(row.prefix+'VoiceGuide').textContent = block || '试听不会保存设置。请在直播伴侣未推流或已将这一路静音时试听。';
    }
  }
  async function previewTaskVoice(row) {
    if (taskPreview?.row === row) { stopTaskPreview('已停止试听。'); return; }
    stopTaskPreview();
    const msg = $(row.prefix+'VoiceStatus'), select = $(row.id);
    const blocked = previewBlock();
    if (blocked) { msg.textContent = blocked; return; }
    if (!taskPreviewConsent && !window.confirm('试听会从本页配置的输出播放，直播伴侣可能采集到。请确认伴侣未推流，或已将这一路静音，再开始试听。')) return;
    taskPreviewConsent = true;
    // 设置页的试听和任务试听也不能同时响；不改动任何实际播报队列。
    ++previewTicket;
    const globalAudio = $('ttsPreviewAudio');
    globalAudio.pause(); globalAudio.removeAttribute('src'); globalAudio.style.display = 'none';
    const p = {row, selected:select.value, identity:token, audio:new Audio(), controller:new AbortController()};
    taskPreview = p;
    const signal = p.controller.signal;
    const valid = () => taskPreview === p && token === p.identity && select.value === p.selected;
    const check = async () => {
      // 不用 loadTasks，以免刷新把用户尚未保存的音色选择冲掉。
      const tasks = await req('/live/tasks', {signal});
      if (hasUnsafeTask(tasks) || previewBlock()) throw new Error('当前有播报任务或状态未确认，请在备播时试听。');
    };
    p.timeout = setTimeout(() => { if (valid()) stopTaskPreview('试听超时，请重试。'); }, 30000);
    renderTaskPreviews();
    msg.textContent = '正在准备'+row.role+'试听…';
    try {
      await check();
      if (!valid()) return;
      let voice = state.voices.find(v => String(v.id) === p.selected && v.status === 'ready');
      if (p.selected === '') {
        const catalog = await req('/tts/voices', {signal});
        const def = catalog.voices?.find(v => v.id === catalog.current && v.note !== '克隆');
        voice = def && {id:def.voice_id, name:def.name};
      }
      if (!valid()) return;
      if (!Number.isSafeInteger(voice?.id) || voice.id <= 0) throw new Error('这个音色不在可用目录，请刷新音色或另选。');
      await applySink(p.audio, true);
      if (!valid()) return;
      const query = new URLSearchParams({preview:'true', voice_id:String(voice.id), text:voiceSample});
      const r = await req('/audio/synthesize?'+query, {method:'POST',signal});
      if (!valid()) return;
      await check();
      if (!valid()) return;
      await applySink(p.audio, true);
      if (!valid()) return;
      if (state.tts?.provider === 'mock' || r?.provider === 'mock' || r?.degraded) throw new Error('未配置可用的真实音色，不把静音占位当作试听。');
      if (!r?.url) throw new Error('服务端未返回所选音色的试听音频。');
      p.audio.onended = () => { if (valid()) stopTaskPreview('已听完：'+voice.name); };
      p.audio.onerror = () => { if (valid()) stopTaskPreview('音频未能播放，请检查网络或输出设备。'); };
      p.audio.src = normUrl(r.url);
      await p.audio.play();
      if (!valid()) return;
      msg.textContent = '正在试听：'+voice.name;
      let checking = false;
      p.watch = setInterval(async () => {
        if (checking || !valid()) return;
        checking = true;
        try { await check(); }
        catch (_) { if (valid()) stopTaskPreview('播报状态已变化或无法核对，试听已停止。'); }
        finally { checking = false; }
      }, 1500);
    } catch (e) {
      if (valid()) stopTaskPreview('试听未能完成：'+e.message);
    }
  }
  for (const row of taskVoiceRows) {
    $(row.id+'Preview')?.addEventListener('click', () => previewTaskVoice(row));
    $(row.id).addEventListener('change', () => {
      if (taskPreview) stopTaskPreview();
      const msg = $(row.prefix+'VoiceStatus'); if (msg) msg.textContent = '';
      renderTaskPreviews();
    });
  }
  for (const [id,prefix] of [['taskAdvanced','task'],['newTaskVoices','newTask']]) {
    $(id)?.addEventListener('toggle', () => {
      if (!$(id).open) { taskPreviewConsent = false; if (taskPreview?.row.prefix === prefix) stopTaskPreview(); }
    });
  }
  window.addEventListener('pagehide', () => stopTaskPreview());
  document.addEventListener('visibilitychange', () => { if (document.hidden) { taskPreviewConsent = false; stopTaskPreview(); } });

  // ---------------------------------------------------------------- 数据加载
  function roomLabel(r) {
    const name = r.remark || r.title || r.anchor_name;
    return [name, r.room_id].filter(Boolean).join(' · ') || '直播间 #' + r.id;
  }

  function roomNote(r) {
    return `<div class="room-note">${r.remark ? `<strong>${esc(r.remark)}</strong>` : ''}
      <button class="text-btn" type="button" data-edit-note="${r.id}" aria-label="${r.remark ? '修改' : '添加'}房间 ${esc(r.room_id)} 的备注">${r.remark ? '修改备注' : '＋ 添加备注'}</button></div>`;
  }

  function renderRoomChoices() {
    const opts = state.rooms.map((r) => `<option value="${r.id}">${esc(roomLabel(r))}</option>`).join('');
    const previousRoom = $('newTaskRoom').value;
    $('newTaskRoom').innerHTML = opts || '<option value="">请先添加直播间</option>';
    if (state.rooms.some(r => String(r.id) === previousRoom)) $('newTaskRoom').value = previousRoom;
    else if (previousRoom && opts) $('newTaskRoom').add(new Option('请重新选择直播间', '', true, true), 0);
    for (const id of ['scRoom', 'impRoom', 'moveTarget']) {
      const select = $(id), previous = select.value;
      select.innerHTML = '<option value="">' + (id === 'moveTarget' ? '移动到…' : '请选择话术分类') +
        '</option><option value="shared">通用话术（所有直播间）</option>' + opts;
      if (previous && [...select.options].some(o => o.value === previous)) select.value = previous;
      else if (previous && id === 'impRoom') resetImport();
    }
    renderScripts();
    renderDesk();
  }

  async function loadRooms() {
    state.rooms = await get('/live/rooms'); roomsKnown = true;
    renderRooms();
  }

  function renderRooms() {
    renderRoomChoices();
    $('roomBody').innerHTML = state.rooms.length ? state.rooms.map((r) =>
      `<tr><td>${roomNote(r)}</td><td>${esc(r.room_id || '—')}</td><td>${esc(r.title || r.anchor_name || '—')}</td><td>${roomLink(r)}</td>
        <td><button type="button" class="text-btn delete-room" data-delete-room="${r.id}" aria-haspopup="dialog" aria-label="删除直播间 ${esc(roomLabel(r))}">删除</button></td></tr>`
    ).join('') : '<tr><td colspan="5" class="empty">暂无记录，请在上方添加直播间</td></tr>';
    refreshPrefetch();
  }

  async function loadVoices() {
    state.voices = await get('/voice/list');
    const opts = '<option value="">跟随服务端默认</option>' + state.voices.filter((v) => v.status === "ready").map((v) =>
      `<option value="${v.id}">${esc(v.name)}${v.is_cloned ? ' · 克隆' : ''}${v.status !== 'ready' ? ' （' + v.status + '）' : ''}</option>`).join('');
    for (const row of taskVoiceRows) {
      const select = $(row.id), old = select.value;
      select.innerHTML = opts;
      setRoleVoice(select, old);
    }
    renderTaskPreviews();
    if (state.cfg && state.cfg.industries) {
      $('taskIndustry').innerHTML = state.cfg.industries.map((i) => `<option>${i}</option>`).join('');
    }
  }

  function setRoleVoice(select, id) {
    select.querySelectorAll('[data-saved-only]').forEach(o => o.remove());
    const value = id == null ? '' : String(id);
    if (value && !Array.from(select.options).some(o => o.value === value)) {
      const old = new Option('旧版音色（保留原设置，可另选）', value);
      old.dataset.savedOnly = 'true';
      select.add(old);
    }
    select.value = value;
  }
  function setComposerVoices(source) {
    if (!$('newTaskAnchorVoice')) return;
    setRoleVoice($('newTaskAnchorVoice'), source?.anchor_voice_id);
    setRoleVoice($('newTaskAssistantVoice'), source?.assistant_voice_id);
    renderTaskPreviews();
  }

  // 把当前任务的设置回填到高级设置面板，避免选任务后显示上一份参数
  function fillTaskCfg(t) {
    if (!t) return;
    const c = t.schedule_config || {};
    $('taskIndustry').value = t.industry || '通用';
    setRoleVoice($('taskAnchorVoice'), t.anchor_voice_id);
    setRoleVoice($('taskAssistantVoice'), t.assistant_voice_id);
    renderTaskPreviews();
    $('cfgSwitchProb').value = String(c.assistant_switch_probability ?? 0.1);
    $('cfgMinInterval').value = String(c.min_same_text_interval_seconds ?? 30);
    $('cfgReportInterval').value = String(c.report_time_interval_seconds ?? 300);
    $('cfgWelcomeCooldown').value = String(c.welcome_cooldown_seconds ?? 20);
    $('cfgMaxQueue').value = String(c.max_queue_size ?? 50);
    $('cfgMaxSkips').value = String(c.max_consecutive_skips ?? 100);
    $('taskCfgStatus').textContent = '';
  }

  // base 传当前任务现存的 schedule_config（保存时用）；新建任务传 null，未暴露字段走后端默认值
  function readTaskCfg(base) {
    const num = (id, d) => { const v = parseFloat($(id).value); return isNaN(v) ? d : v; };
    const intOr = (id, d) => { const v = parseInt($(id).value, 10); return isNaN(v) ? d : v; };
    return {
      industry: $('taskIndustry').value || '通用',
      anchor_voice_id: $('taskAnchorVoice').value ? parseInt($('taskAnchorVoice').value, 10) : null,
      assistant_voice_id: $('taskAssistantVoice').value ? parseInt($('taskAssistantVoice').value, 10) : null,
      schedule_config: Object.assign({}, base || {}, {
        assistant_switch_probability: num('cfgSwitchProb', 0.1),
        min_same_text_interval_seconds: intOr('cfgMinInterval', 30),
        report_time_interval_seconds: intOr('cfgReportInterval', 300),
        welcome_cooldown_seconds: intOr('cfgWelcomeCooldown', 20),
        max_queue_size: intOr('cfgMaxQueue', 50),
        max_consecutive_skips: intOr('cfgMaxSkips', 100),
      }),
    };
  }

  // 导航不发播控指令；真正的动作始终绑定点击时选中的任务。
  let workspaceLoaded = false, roomsKnown = false, taskLoadSeq = 0, deskRevision = 0;
  let commandBusy = false, captureBusy = false, createBusy = false, captureReceipt = null;
  let returnToTaskAfterRoom = false, taskCreateNeedsCheck = false;

  function setDeskFeedback(message, error = false) {
    document.getElementById('deskToast')?.remove();
    const box = $('deskFeedback');
    box.textContent = message || '';
    box.hidden = !message;
    box.classList.toggle('problem', error);
  }
  function statusText(s) {
    return {idle:'待播报', running:'播报中', paused:'已暂停', stopped:'已结束'}[s] || '状态待确认';
  }
  function renderLiveLink() {
    const t = state.currentTask, link = $('backToLive');
    link.hidden = !(t && (t.status === 'running' || t.status === 'paused')) || $('tab-live').classList.contains('active');
    if (!link.hidden) {
      link.textContent = statusText(t.status) + ' · 返回现场';
      link.setAttribute('aria-label', '返回' + (t.name || '当前任务') + '的播报现场');
    }
  }
  // 只在成功开播后记住选择，其他任务的未提交草稿不带到下一场。
  let libraryDraft = null, scriptsLoaded = false;
  function renderPlaybackLibrary(t, ready, busy) {
    $('libraryPicker').hidden = !t;
    if (!t) { libraryDraft = null; return; }
    const latest = state.tasks.filter(x => x.room_id === t.room_id && x.playback_library)
      .sort((a,b) => String(b.started_at || '').localeCompare(String(a.started_at || '')))[0];
    const saved = ready ? latest?.playback_library : t.playback_library;
    if (!ready || libraryDraft?.task !== t.id) {
      libraryDraft = {task:t.id, room_id:t.room_id, include_shared:!ready && !saved, ...saved};
    }
    const pick = $('playLibrary'), check = $('playShared');
    const counts = new Map();
    for (const s of library) {
      if (s.enabled && s.trigger === 'always' && ['anchor','assistant'].includes(s.role))
        counts.set(s.room_id, (counts.get(s.room_id) || 0) + 1);
    }
    const options = state.rooms.map(r => [r.id, roomLabel(r)]);
    options.push([null, '通用话术']);
    const rid = libraryDraft.room_id, sharedOnly = rid === null;
    const missing = !options.some(([key]) => key === rid);
    if (missing) options.unshift([rid, '话术库不可用，请重新选择']);
    pick.replaceChildren(...options.map(([key,name]) =>
      new Option(name + (scriptsLoaded ? '（' + (counts.get(key) || 0) + ' 条主稿）' : ''), key ?? 'shared')));
    pick.value = String(rid ?? 'shared');
    check.checked = !sharedOnly && libraryDraft.include_shared;
    $('sharedOption').hidden = sharedOnly;
    pick.disabled = check.disabled = busy || !ready;
    const count = counts.get(rid) || 0, total = count + (check.checked ? counts.get(null) || 0 : 0);
    const warning = missing || !scriptsLoaded || !count;
    $('libraryHint').classList.toggle('warn', warning || rid !== t.room_id || check.checked);
    $('libraryHint').textContent = missing ? '请刷新任务或选择可用的话术库。' :
      !scriptsLoaded ? '请刷新任务，核对本场话术。' :
      !count ? '所选库没有已启用的主循环话术，请先添加或换库。' :
      (sharedOnly ? '只播通用话术' : (rid === t.room_id ? '本房专属' : '已选其他直播间的话术') +
        (check.checked ? ' + 通用话术' : '，不含通用话术')) + ' · ' + total + ' 条主稿' +
        (ready ? '' : ' · 结束播报后可换库');
    if (ready && warning) $('btnStart').disabled = true;
  }
  $('playLibrary').addEventListener('change', () => {
    libraryDraft.room_id = roomNumber($('playLibrary').value);
    libraryDraft.include_shared = false;
    renderDesk();
  });
  $('playShared').addEventListener('change', () => {
    libraryDraft.include_shared = $('playShared').checked;
    renderDesk();
  });

  function renderDesk() {
    renderLiveLink();
    const t = state.currentTask, st = t && t.status, hasRoom = !!state.rooms.length;
    const running = st === 'running', paused = st === 'paused', ready = st === 'idle' || st === 'stopped';
    const name = t ? (t.name || '未命名任务') : '';
    const room = t && state.rooms.find(r => r.id === t.room_id);
    $('stageRoom').textContent = !t ? '' : room ? roomLabel(room) : '直播间资料未加载';
    $('taskPill').textContent = !workspaceLoaded ? '读取中' : t ? statusText(st) : '未建任务';
    $('taskPill').className = 'pill' + (running ? ' on' : paused ? ' alert-warn' : '');
    $('stageTitle').textContent = !workspaceLoaded ? '正在读取任务…' : t ? name : !roomsKnown ? '直播间资料未加载' : hasRoom ? '创建第一场播报任务' : '先添加你的直播间';
    $('stageHint').textContent = !workspaceLoaded ? '正在核对直播间和任务。' :
      !t ? (!roomsKnown ? '请先刷新任务与直播间，再决定下一步。' : hasRoom ? '点上方「新建任务」，把这场播报安排好。创建不会开播。' : '输入你有权使用的房间标识或直播间链接。') :
      running ? '正在按任务话术播报。临时通知可直接插播，暂停不会关掉直播间。' :
      paused ? '自动播报已暂停。可以手动插播，也可以从这里继续。' :
      st === 'stopped' ? '这次播报已结束。查看场后记录，或用原任务再次开始。' :
      ready ? '话术和出声设备准备好后再开始。需要接收弹幕时，请单独开启授权接收。' : '服务端未返回可操作的任务状态，请刷新任务。';
    $('btnPrepare').hidden = !workspaceLoaded || !!t || hasRoom;
    $('btnStart').hidden = !ready; $('btnPause').hidden = !running; $('btnResume').hidden = !paused;
    $('btnStop').hidden = !(running || paused); $('btnReview').hidden = st !== 'stopped';
    if (t && $('taskSelect').selectedOptions[0]?.value === String(t.id)) $('taskSelect').selectedOptions[0].textContent = name + ' · ' + statusText(st);
    $('copyTaskBox').hidden = !t;
    const busy = commandBusy || captureBusy || createBusy;
    for (const id of ['btnStart','btnPause','btnResume','btnStop','taskSelect','btnRefreshTasks','btnGoLive','btnEndLive','btnCreateTask','btnSaveTaskCfg']) $(id).disabled = busy;
    renderPlaybackLibrary(t, ready, busy);
    $('btnNewTask').disabled = busy || !workspaceLoaded || !roomsKnown;
    $('btnCreateTask').disabled = busy || !workspaceLoaded || !hasRoom || taskCreateNeedsCheck;
    $('btnCreateTask').textContent = createBusy ? '正在创建…' : '创建任务';
    $('btnCloseTask').disabled = createBusy;
    $('btnCloseTask').textContent = taskCreateNeedsCheck ? '返回并刷新任务' : '返回工作台';
    $('newTaskName').disabled = $('newTaskRoom').disabled = $('copyTaskConfig').disabled = createBusy;
    if ($('newTaskAnchorVoice')) $('newTaskAnchorVoice').disabled = $('newTaskAssistantVoice').disabled = createBusy;
    renderTaskPreviews();
    $('newTaskNeedsRoom').hidden = !roomsKnown || hasRoom;
    $('newTaskHint').textContent = !t ? '创建后不会自动开始播报。' : running || paused ? '为下一场做准备，不切走当前播报，也不会自动开播。' : '新任务只加入列表，当前所选任务不变。';
    $('btnSaveTaskCfg').disabled = busy || !t;
    $('taskAdvanced').hidden = !t;
    $('firstSteps').hidden = !workspaceLoaded || !roomsKnown || !!t;
    if (!roomsKnown) $('btnPrepare').hidden = true;
    $('showDesk').hidden = !t; $('audioPath').hidden = !t;
    $('reviewTarget').textContent = t ? '当前任务：' + name : '尚未选择任务';
    $('btnSkip').disabled = !(running || paused) || busy;
    $('btnSpeak').disabled = !(running || paused) || busy;
    $('btnAiGen').disabled = !t || busy;
    $('manualText').disabled = !t;
    $('manualText').placeholder = running || paused ? '输入一句临时通知或回答' : '可先写好，开始播报后发送';
  }

  function renderCapture(ds, failed = false) {
    const t = state.currentTask;
    const receipt = t && captureReceipt?.taskId === t.id ? captureReceipt.collecting : null;
    const running = failed ? null : typeof ds?.running === 'boolean' ? ds.running : receipt;
    const seen = running === true && ds?.kind === 'authorized_push' && ds.received_event === true;
    $('captureStatus').textContent = running == null ? '待核对' : !running ? '未开启' : seen ? '已收到事件' : '等待授权来源';
    $('captureStatus').className = 'pill' + (failed ? ' alert-warn' : seen ? ' on' : '');
    $('captureHint').textContent = failed ? '暂时读不到状态，请刷新任务。' : seen ?
      '已接收 ' + Number(ds.accepted || 0) + ' 条授权上报。' : running ?
      '已开启收件，还没有收到外部事件。请在已授权的来源服务端配置本任务接收地址、房间标识和接入密钥。' :
      '先开启接收，再对接你已获授权的弹幕来源。这里不会替你登录平台、抓取网页或开始推流。';
    $('btnGoLive').hidden = running === true;
    $('btnEndLive').hidden = running !== true;
    $('btnEventKey').hidden = running !== true;
    $('btnRevokeKey').hidden = running !== true || ds?.key_configured !== true;
  }
  let keyActionBusy = false;
  function discardKey() {
    $('evtToken').value = ''; $('evtToken').type='password'; $('btnShowKey').textContent='显示'; $('evtUrl').value = ''; $('evtRoom').value = ''; $('evtExpiry').textContent = '';
    if ($('eventKeyDialog').open) $('eventKeyDialog').close();
  }
  $('eventKeyDialog').addEventListener('close', () => { if (!$('eventKeyDialog').open) discardKey(); });
  $('btnCloseKey').addEventListener('click', discardKey);
  $('btnShowKey').addEventListener('click', () => {
    const field = $('evtToken'), show = field.type === 'password';
    field.type = show ? 'text' : 'password'; $('btnShowKey').textContent = show ? '隐藏' : '显示';
  });
  $('btnCopyKey').addEventListener('click', async () => {
    const field = $('evtToken');
    if (!field.value || !$('eventKeyDialog').open) return;
    try {
      if (!navigator.clipboard) throw Error();
      await navigator.clipboard.writeText(field.value); toast('已复制本任务接入密钥，请只粘贴到受信任的适配器。');
    } catch (_) {
      field.type='text'; $('btnShowKey').textContent='隐藏'; field.focus(); field.select();
      toast('已选中密钥，请手动复制。');
    }
  });
  window.addEventListener('pagehide', discardKey);
  async function manageEventKey(revoke) {
    const t = state.currentTask, identity = token, version = deskRevision;
    if (!t || keyActionBusy || captureBusy || commandBusy) return;
    if (!window.confirm(revoke ? '撤销当前任务的弹幕接入密钥？' : '生成新密钥？原接入密钥将立即失效。')) return;
    keyActionBusy = true; const target = '/live/tasks/' + t.id + '/events';
    try {
      const r = revoke ? await del(target + '/key') : await post(target + '/key',{ttl_seconds:3600});
      if (identity !== token || state.currentTask?.id !== t.id || version !== deskRevision) return;
      discardKey();
      if (!revoke) {
        const expected = API + target;
        if (r.endpoint !== expected || !r.token || !r.room_id || !r.expires_at) throw Error('接口返回的接入信息不完整。');
        $('evtUrl').value = new URL(expected,location.origin).href;
        $('evtRoom').value = r.room_id; $('evtToken').value = r.token;
        $('evtExpiry').textContent = '到期时间：' + new Date(Number(r.expires_at)*1000).toLocaleString();
        $('eventKeyDialog').showModal();
      } else setDeskFeedback('接入密钥已撤销，旧密钥不会再接收新事件。');
      await refreshStats();
    } catch(e) { if (state.currentTask?.id === t.id) setDeskFeedback('接入凭据操作未确认：' + e.message,true); }
    finally { keyActionBusy=false; }
  }
  $('btnEventKey').addEventListener('click', () => manageEventKey(false));
  $('btnRevokeKey').addEventListener('click', () => manageEventKey(true));
  function clearTaskView() {
    discardKey();
    if ($('copyTaskConfig').checked) setComposerVoices(null);
    taskPreviewConsent = false; stopTaskPreview();
    ++deskRevision; captureReceipt = null; $('copyTaskConfig').checked = false; renderCapture(null);
    setDeskFeedback(''); $('manualText').value = ''; $('taskStats').replaceChildren();
    $('phoneListenBox').style.display = 'none'; $('phoneListenUrl').value = '';
    $('alertSummary').textContent = '正在读取…'; $('alertLevel').textContent = '—'; $('alertLevel').className = 'pill'; $('alertList').replaceChildren();
    $('feed').replaceChildren();
    if (memberTimer) { clearTimeout(memberTimer); memberTimer = null; }
    memberBuf.length = 0; seenCaptureIds.clear();
  }

  async function loadTasks() {
    const seq = ++taskLoadSeq;
    const tasks = await get('/live/tasks');
    if (seq !== taskLoadSeq) return;
    const prev = state.currentTask && state.currentTask.id;
    state.tasks = tasks;
    const t = tasks.find(x => x.id === prev) || tasks.find(x => x.status === 'running') || tasks.find(x => x.status === 'paused') || tasks[0] || null;
    $('taskSelect').innerHTML = tasks.length ? tasks.map(x => '<option value="' + x.id + '">' + esc(x.name || '未命名任务') + ' · ' + statusText(x.status) + '</option>').join('') : '<option value="">暂无播报任务</option>';
    if (t) $('taskSelect').value = String(t.id);
    state.currentTask = t; workspaceLoaded = true;
    if ((t && t.id) !== prev) { closeWs(); clearTaskView(); }
    renderDesk();
    if (t && (t.status === 'running' || t.status === 'paused')) connectWs(t.id);
    fillTaskCfg(t);
    await refreshStats();
    await loadLogs();
  }

  async function refreshStats() {
    const t = state.currentTask;
    if (!t) { $('taskStats').innerHTML = ''; return; }
    const rev = deskRevision;
    if (refreshStats.busy === t.id) return;   // 上一轮还没回来就别再发：3 秒一次叠上慢请求会打满限流
    refreshStats.busy = t.id;
    try {
      const s = await get(`/live/tasks/${t.id}/stats`);
      const cells = [
        ['订阅端', s.subscribers ?? 0],
        ['当前角色', s.role === 'assistant' ? '助播' : '主播'],
        ['主播话术', s.anchor_scripts ?? 0],
        ['助播话术', s.assistant_scripts ?? 0],
        ['距上次播报', (s.last_speak_age_s ?? '-') + 's'],
        ['连跳', (s.consecutive_skips ?? 0) + '/' + (s.max_consecutive_skips ?? '-')],
      ];
      // 本地播放完成率：口径是「下发后客户端回报播完」，不等于观众听到
      let summary = null;
      try { summary = await get(`/live/tasks/${t.id}/playback/summary`); } catch (e) { summary = null; }
      if (!state.currentTask || state.currentTask.id !== t.id || rev !== deskRevision) return;
      // The live runtime reports pause changes made on another device; no guessed attendance metrics.
      if (s.running === true && typeof s.paused === 'boolean') {
        const next = s.paused ? 'paused' : 'running';
        if (t.status !== next) {
          const match = await get('/live/tasks/' + t.id);
          if (rev !== deskRevision || state.currentTask?.id !== t.id) return;
          Object.assign(t, match); renderDesk();
        }
      } else if (s.running === false && (s.auto_stopped_reason || t.status === 'running' || t.status === 'paused')) {
        // Idle stats alone cannot prove why it stopped. Confirm persisted status without issuing a command.
        try {
          const match = await get('/live/tasks/' + t.id);
          if (rev !== deskRevision || state.currentTask?.id !== t.id) return;
          if (match && t.status !== match.status) { Object.assign(t, match); renderDesk(); }
        } catch (_) { /* Keep last confirmed task status. */ }
      }
      renderCapture(s.danmaku_source);
      if (summary) {
        const rate = summary.local_completion_rate == null ? '-' : Math.round(summary.local_completion_rate * 100) + '%';
        cells.push(['本地完成率', rate]);
        cells.push(['下发/完成', `${summary.dispatched}/${summary.local_completed}`]);
      }
      let html = cells.map(([k, v]) => `<div class="stat"><b>${v}</b><span>${k}</span></div>`).join('');
      // 出声端：手机伴听页一连上，服务端就把 SPEAK 改发给手机，控制台不再有声。
      // 不说清楚，人会当成「PC 突然不播了」。
      if (s.speaker) {
        html += `<div class="stat" style="width:auto"><b>${s.speaker === 'monitor' ? '手机' : 'PC'}</b><span>当前出声</span></div>`;
      }
      // 同一角色连了多路：服务端只投一路，但多开的伴听页会让人误以为「双声/回声」，
      // 这里显式标出来，排查时先排除自己多开这一层。
      if ((s.speaker_count ?? 0) > 1) {
        html += `<div class="stat" style="width:auto"><b>${s.speaker_count} 路</b><span>同端多开</span></div>`;
      }
      if (s.auto_stopped_reason) {
        html += `<div class="stat" style="width:auto"><b>已自动停止</b><span>${esc(s.auto_stopped_reason)}</span></div>`;
      }
      const ds = s.danmaku_source;
      if (ds?.kind === 'authorized_push') {
        html += '<div class="stat"><b>' + Number(ds.accepted || 0) + '</b><span>授权接收</span></div>';
        html += '<div class="stat"><b>' + Number(ds.duplicates || 0) + '</b><span>已去重</span></div>';
        if (Number(ds.last_received_at) > 0) html += '<div class="stat"><b>' + esc(new Date(ds.last_received_at*1000).toLocaleTimeString()) + '</b><span>最近接收</span></div>';
      }
      $('taskStats').innerHTML = s.running === false && !s.auto_stopped_reason ? '<p class="hint">播报开始后显示本场运行指标。</p>' : html;
    } catch (e) {
      if (rev === deskRevision && state.currentTask?.id === t.id) { $('taskStats').textContent = '暂时读不到运行指标，请刷新。'; renderCapture(null, true); }
    } finally { if (refreshStats.busy === t.id) refreshStats.busy = null; }
  }

  // 播报接口的 room_id 会包含通用稿。管理按实际归属互斥分类。
  let library = [], scope = '', scriptRequest = 0, moving = false, deleteTimer;
  const ownerKey = s => s.room_id == null ? 'shared' : String(s.room_id);
  const roomNumber = key => key === 'shared' ? null : Number(key);
  const roomQuery = key => key && key !== 'shared' ? '?room_id=' + key : '';

  async function loadScripts() {
    const seq = ++scriptRequest;
    const rows = await get('/scripts');
    if (seq !== scriptRequest) return;
    const old = new Map(library.map(s => [s.id, ownerKey(s)]));
    library = rows; scriptsLoaded = true;
    renderDesk();
    const stable = new Set(rows.filter(s => old.get(s.id) === ownerKey(s)).map(s => s.id));
    state.picked = state.picked.filter(id => stable.has(id));
    renderScripts();
  }

  function chooseScope(key) {
    if (key === scope) return;
    const draft = ['scText','scKeywords','scProduct'].some(id => $(id).value.trim());
    const file = $('impFile').files.length > 0;
    scope = key;
    state.picked = [];
    $('scriptSearch').value = '';
    $('scRoom').value = draft ? '' : key;
    $('impRoom').value = file ? '' : key;
    if (draft || file) toast('已保留草稿或文件，请重新选择所属分类后再提交');
    resetImport();
    renderScripts();
    refreshPrefetch();
  }

  function renderScripts() {
    const labels = new Map([['', '全部'], ['shared', '通用话术']]);
    for (const r of state.rooms) labels.set(String(r.id), roomLabel(r));
    const counts = new Map([['', library.length]]);
    for (const s of library) {
      const k = ownerKey(s);
      if (!labels.has(k)) labels.set(k, '直播间 #' + k);
      counts.set(k, (counts.get(k) || 0) + 1);
    }
    if (!labels.has(scope)) return chooseScope('');
    const rooms = $('scriptRooms');
    const hadFocus = rooms.contains(document.activeElement);
    rooms.innerHTML = [...labels].map(([key, name]) =>
      `<button type="button" data-scope="${key}" aria-pressed="${key === scope}">${esc(name)}<b>${counts.get(key) || 0}</b></button>`).join('');
    const active = rooms.querySelector('[aria-pressed=true]');
    if (hadFocus) active.focus({preventScroll:true});
    if (rooms.clientWidth) rooms.scrollLeft = active.offsetLeft - rooms.firstElementChild.offsetLeft - 12;
    const query = $('scriptSearch').value.trim().toLowerCase();
    state.scripts = library.filter(s => (!scope || ownerKey(s) === scope) &&
      (!query || [s.text, ...(s.keywords || [])].some(t => t.toLowerCase().includes(query))));
    const hint = !scope ? '选择直播间后，新增和导入会自动归入该房间。' :
      scope === 'shared' ? '通用话术可供各房间选用，开播前请核对价格和活动。' :
      '这里只显示专属话术。可在工作台勾选同时使用通用话术。';
    $('scriptScope').textContent = `${labels.get(scope)} · ${state.scripts.length} 条　${hint}`;
    $('btnSeed').disabled = !scope || !roomsKnown;
    $('btnPrefetch').hidden = scope === 'shared';
    $('btnPrefetch').textContent = scope ? '预合成本房及通用话术' : '预合成全部话术';
    $('moveTarget').value = '';
    disarmBulkDelete();
    const alive = new Set(state.scripts.map((s) => s.id));
    state.picked = state.picked.filter((id) => alive.has(id));
    $('scriptBody').innerHTML = state.scripts.length ? state.scripts.map((s) => `
      <tr>
        <td><input type="checkbox" data-pick="${s.id}" ${state.picked.includes(s.id) ? 'checked' : ''}></td>
        <td>${s.role === 'assistant' ? '助播' : '主播'}</td>
        <td>${esc(triggerText(s.trigger))}</td>
        <td>${esc((s.keywords || []).join(',')) || '-'}</td>
        <td>${scope ? '' : `<span class="script-owner${s.room_id == null ? ' shared' : ''}">${esc(labels.get(ownerKey(s)))}</span>`}${esc(s.text)}</td>
        <td class="num">${s.priority}</td>
        <td><input type="checkbox" ${s.enabled ? 'checked' : ''} data-toggle="${s.id}"></td>
        <td><button class="ghost" data-del="${s.id}" style="padding:3px 10px">删除</button></td>
      </tr>`).join('') : `<tr><td colspan="8" class="empty">${query ? '没有匹配的话术，试试其他关键词' : '这里还没有话术，可点击「写话术」或「导入文档」'}</td></tr>`;
    syncBulkBar();
  }

  // 选中状态 → 工具栏。三态全选框（全选/部分/未选）用 indeterminate 表示，
  // 不然「已勾 3 条」和「一条没勾」在框上看起来一样。
  function syncBulkBar() {
    const all = state.scripts.map((s) => s.id);
    const n = state.picked.length;
    const pickAll = $('pickAll');
    pickAll.checked = all.length > 0 && n === all.length;
    pickAll.indeterminate = n > 0 && n < all.length;
    pickAll.disabled = all.length === 0;
    $('bulkCount').textContent = `已选 ${n} 条` + (n && n < all.length ? `（共 ${all.length} 条）` : '');
    $('bulkBar').hidden = all.length === 0;
    $('moveTarget').disabled = !n || moving;
    $('btnMove').disabled = !n || moving || !$('moveTarget').value;
    $('btnMove').textContent = '移动';
    if (!n) $('moveTarget').value = '';
    ['btnBulkEnable', 'btnBulkDisable', 'btnBulkDelete', 'btnBulkClear', 'bulkTrigger', 'bulkRole', 'bulkPriority']
      .forEach((id) => { $(id).disabled = n === 0; });
  }

  // 批量：一次请求，结果里成功几条、失败几条都如实说。
  // 不逐条发请求是刻意的——80 条 × 单条 PATCH 在真机上要顿一两秒，用户会重复点。
  async function bulkScripts(action, extra) {
    const ids = state.picked.slice();
    if (!ids.length) return;
    $('btnMove').textContent = '移动';
    if (action === 'delete') {
      // 删话术不可撤销，且这里没有 confirm 可弹（项目禁用 confirm），
      // 改成「第一次点变成确认态」，再点一次才执行。
      if ($('btnBulkDelete').dataset.armed !== '1') {
        $('btnBulkDelete').dataset.armed = '1';
        $('btnBulkDelete').textContent = `确认删除 ${ids.length} 条？`;
        $('bulkHint').textContent = '再点一次执行，5 秒后自动取消';
        deleteTimer = setTimeout(() => disarmBulkDelete(), 5000);
        return;
      }
    } else {
      // 做过别的批量操作就撤回删除确认态：否则「点删除→改主意→点启用→再点删除」
      // 会在删除按钮仍是确认态时直接删掉，等于绕过了二次确认。
      disarmBulkDelete();
    }
    try {
      const r = await post('/scripts/bulk', Object.assign({ ids, action }, extra || {}));
      if (action === 'delete') {
        state.picked = [];
      } else {
        // 改完的 id 保持选中：用户常常「批量改成关键词」后接着「批量停用」
      }
      disarmBulkDelete();
      await loadScripts();
      await refreshPrefetch();
      const parts = [`已${BULK_VERB[action] || action} ${r.ok} 条`];
      if (r.failed && r.failed.length) parts.push(`${r.failed.length} 条失败`);
      if (r.missing && r.missing.length) parts.push(`${r.missing.length} 条已不存在`);
      toast(parts.join('，'), !!(r.failed && r.failed.length));
      if (r.failed && r.failed.length) {
        $('bulkHint').textContent = '失败原因：' + r.failed.slice(0, 3).map((f) => `#${f.id} ${f.reason}`).join('；');
      }
    } catch (err) {
      disarmBulkDelete();
      toast(err.message, true);
    }
  }

  const BULK_VERB = { enable: '启用', disable: '停用', delete: '删除', trigger: '改触发', role: '改角色', priority: '改优先级' };

  function disarmBulkDelete() {
    clearTimeout(deleteTimer);
    const b = $('btnBulkDelete');
    b.dataset.armed = '';
    b.textContent = '批量删除';
    $('bulkHint').textContent = '';
  }

  async function refreshPrefetch() {
    try {
      const key = scope;
      $('pfSummary').textContent = '';
      if (key === 'shared') return;
      const q = roomQuery(key);
      const st = await get('/scripts/prefetch/status' + q);
      if (key !== scope) return;
      if (!st.total) { $('pfSummary').textContent = ''; return; }
      const pct = Math.round((st.coverage || 0) * 100);
      $('pfSummary').textContent = `预合成 ${st.ready}/${st.total}（${pct}%）`
        + (st.stale ? ` · ${st.stale} 条文本已改待重合成` : '')
        + (st.with_variables ? ` · ${st.with_variables} 条含变量走实时` : '');
    } catch (e) { $('pfSummary').textContent = ''; }
  }

  function triggerText(t) {
    return { always: '主循环', opening: '开场白', keyword: '关键词', welcome: '进场', follow: '关注', gift: '礼物', like: '点赞', report_time: '报时', manual: '手动', order: '互动口令' }[t] || t;
  }

  function captureSourceName(source) {
    return ({authorized_push:'授权上报', simulated:'模拟', manual:'人工', android_manual:'人工', client_report:'外部上报'})[source] || '来源未核验';
  }

  async function loadLogs() {
    const t = state.currentTask;
    if (!t) { $('logBody').innerHTML = '<tr><td colspan="5" class="empty">无任务</td></tr>'; $('dmBody').innerHTML = ''; return; }
    const [logs, dms] = await Promise.all([get(`/live/tasks/${t.id}/logs?limit=50`), get(`/live/tasks/${t.id}/danmaku?limit=50`)]);
    if (state.currentTask?.id !== t.id) return;
    $('logBody').innerHTML = logs.length ? logs.slice().reverse().map((l) => `
      <tr><td class="num" style="width:auto">${fmtTime(l.created_at)}</td><td>${l.role === 'assistant' ? '助播' : '主播'}</td>
      <td>${triggerText(l.trigger)}</td><td>${esc(l.text)}</td><td>${l.played ? '✓' : '-'}</td></tr>`).join('')
      : '<tr><td colspan="5" class="empty">暂无记录</td></tr>';
    $('dmBody').innerHTML = dms.length ? dms.slice().reverse().map((d) => `
      <tr><td class="num" style="width:auto">${fmtTime(d.ts)}</td><td>${esc(d.msg_type)} · ${esc(captureSourceName(d.source))}</td><td>${esc(d.nickname)}</td><td>${esc(d.content)}</td></tr>`).join('')
      : '<tr><td colspan="4" class="empty">暂无弹幕</td></tr>';
  }

  // ---------------------------------------------------------------- 未答问题汇总
  function fmtDateTime(s) {
    if (!s) return '-';
    const d = new Date(s);
    if (isNaN(d)) return String(s);
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  async function loadUnanswered() {
    const t = state.currentTask;
    const sel = $('unansSession');
    const body = $('unansBody');
    const stats = $('unansStats');
    const hint = $('unansHint');
    const dl = $('btnDownloadUnans');
    if (!t) {
      sel.innerHTML = '';
      stats.innerHTML = '';
      body.innerHTML = '<tr><td colspan="5" class="empty">无任务</td></tr>';
      hint.style.display = 'none';
      dl.style.display = 'none';
      return;
    }

    let sessions = [];
    try { sessions = await get(`/live/tasks/${t.id}/sessions?limit=30`); } catch (e) { sessions = []; }
    if (state.currentTask?.id !== t.id) return;
    const keep = sel.value;
    sel.innerHTML = sessions.length
      ? sessions.map((s) => `<option value="${s.id}">${esc(fmtDateTime(s.started_at))} · ${s.open ? '进行中' : '已结束'}${s.unanswered_occurrences ? ` · 未答 ${s.unanswered_occurrences}` : ''}</option>`).join('')
      : '<option value="">暂无场次</option>';
    if (keep && sessions.some((s) => String(s.id) === keep)) sel.value = keep;

    if (!sessions.length) {
      stats.innerHTML = '';
      body.innerHTML = '<tr><td colspan="5" class="empty">还没有直播场次。点「连接弹幕」接入直播间后，这一场的问题才会开始记账。</td></tr>';
      hint.style.display = 'none';
      dl.style.display = 'none';
      return;
    }

    const sid = Number(sel.value || sessions[0].id);
    let report = null;
    try { report = await get(`/live/sessions/${sid}/unanswered`); } catch (e) { report = null; }
    if (state.currentTask?.id !== t.id || Number(sel.value) !== sid) return;
    if (!report) {
      stats.innerHTML = '<div class="stat"><b>—</b><span>报告不可用</span></div>';
      body.innerHTML = '<tr><td colspan="5" class="empty">读取失败</td></tr>';
      hint.style.display = 'none';
      dl.style.display = 'none';
      return;
    }

    const tot = report.totals || {};
    const sess = report.session || {};
    stats.innerHTML = [
      ['未答次数', tot.occurrences == null ? 0 : tot.occurrences],
      ['不同问题', tot.questions == null ? 0 : tot.questions],
      ['已播兜底', tot.spoke == null ? 0 : tot.spoke],
      ['未播兜底', tot.silent == null ? 0 : tot.silent],
    ].map(([k, v]) => `<div class="stat"><b>${v}</b><span>${k}</span></div>`).join('');

    const items = report.items || [];
    body.innerHTML = items.length
      ? items.map((it, i) => `
        <tr><td class="num">${i + 1}</td>
        <td class="num">${it.count}</td>
        <td class="num" style="width:auto">${esc(it.first_at_human || '-')}</td>
        <td>${esc(it.mode_label || it.mode || '-')}</td>
        <td>${esc(it.question)}</td></tr>`).join('')
      : '<tr><td colspan="5" class="empty">这一场没有未答的问题</td></tr>';

    const notes = [];
    if (sess.started_at_human) notes.push(`区间 ${sess.started_at_human} → ${sess.open ? '进行中' : (sess.ended_at_human || '-')}`);
    if (sess.end_reason) notes.push(`结束方式 ${sess.end_reason}`);
    if (report.by_mode && report.by_mode.length) {
      notes.push('原因分布 ' + report.by_mode.map((m) => `${m.label || m.mode} ${m.occurrences}`).join('，'));
    }
    if (items.some((it) => (it.variants || []).length > 1)) notes.push('同义问法已归并，展开见下载的报告');
    hint.textContent = notes.join('；');
    hint.style.display = notes.length ? '' : 'none';

    dl.style.display = items.length ? '' : 'none';
    dl.onclick = () => downloadUnanswered(sid);
  }

  async function downloadUnanswered(sid) {
    try {
      const r = await fetch(`${API}/live/sessions/${sid}/unanswered.md`, {
        headers: token ? { Authorization: 'Bearer ' + token } : {},
      });
      if (!r.ok) throw new Error(`下载失败（${r.status}）`);
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `unanswered-s${sid}.md`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
    } catch (e) {
      toast(e.message || '下载失败', true);
    }
  }

  function fmtTime(s) {
    if (!s) return '-';
    const d = new Date(s);
    return isNaN(d) ? s : d.toLocaleTimeString('zh-CN', { hour12: false });
  }

  // ---------------------------------------------------------------- 播报质量
  function pct(v) { return v == null ? '-' : (v * 100).toFixed(1) + '%'; }
  function ms(v) { return v == null ? '-' : v + ' ms'; }

  async function loadMetrics() {
    const t = state.currentTask;
    if (!t) {
      $('metricsStats').innerHTML = '';
      $('metricsTriggerBody').innerHTML = '<tr><td colspan="4" class="empty">无任务</td></tr>';
      $('metricsHourBody').innerHTML = '<tr><td colspan="4" class="empty">无任务</td></tr>';
      $('metricsWarn').style.display = 'none';
      return;
    }
    const minutes = $('metricsWindow').value;
    let m = null;
    try { m = await get(`/live/tasks/${t.id}/playback/metrics?minutes=${minutes}`); } catch (e) { m = null; }
    if (state.currentTask?.id !== t.id) return;
    if (!m) {
      $('metricsStats').innerHTML = '<div class="stat"><b>—</b><span>接口不可用</span></div>';
      return;
    }
    const lat = m.latency_ms || {};
    // 延迟样本缺失不能显示成「—」当零延迟看，必须写出是没上报还是没数据。
    const p50 = m.latency_state === 'reported' ? ms(lat.p50) : (m.latency_state === 'missing' ? '未上报' : '—');
    const p90 = m.latency_state === 'reported' ? ms(lat.p90) : (m.latency_state === 'missing' ? '未上报' : '—');
    const cells = [
      ['下发', m.dispatched],
      ['本地完成', m.local_completed],
      ['完成率', pct(m.local_completion_rate)],
      ['未完成', m.incomplete],
      ['延迟 p50', p50],
      ['延迟 p90', p90],
      ['延迟最大', m.latency_state === 'reported' ? ms(lat.max) : '—'],
      ['延迟样本', lat.samples],
    ];
    $('metricsStats').innerHTML = cells.map(([k, v]) => `<div class="stat"><b>${v}</b><span>${k}</span></div>`).join('');

    // 只在真的有问题时提示，不做彩色偏好暗示
    const warns = [];
    if (m.truncated) warns.push('记录过多，仅统计最近 2 万条');
    if (m.dispatched >= 10 && m.local_completion_rate != null && m.local_completion_rate < 0.9) {
      warns.push(`本地完成率 ${pct(m.local_completion_rate)} 低于 90%，检查播放端是否卡住`);
    }
    if (m.incomplete > 0 && m.dispatched > 0) warns.push(`有 ${m.incomplete} 条下发后未回报本地播完`);
    if (m.latency_state === 'missing' && m.latency_hint) warns.push(m.latency_hint);
    if (m.outage_state === 'suspect_outage' && m.outage_hint) warns.unshift('疑似播报中断：' + m.outage_hint);
    if (m.stale_pending > 0) warns.push(`${m.stale_pending} 条下发超过 ${m.stale_pending_seconds} 秒仍未回报，播放端可能已掉线`);
    if (warns.length) { $('metricsWarn').style.display = 'flex'; $('metricsWarnText').textContent = warns.join('；'); }
    else { $('metricsWarn').style.display = 'none'; }

    const trig = Object.entries(m.by_trigger || {});
    $('metricsTriggerBody').innerHTML = trig.length ? trig.map(([k, v]) => `
      <tr><td>${triggerText(k)}</td><td class="num">${v.dispatched}</td><td class="num">${v.completed}</td><td class="num">${pct(v.rate)}</td></tr>`).join('')
      : '<tr><td colspan="4" class="empty">暂无数据</td></tr>';

    const hours = Object.entries(m.by_hour || {});
    $('metricsHourBody').innerHTML = hours.length ? hours.map(([k, v]) => `
      <tr><td class="num" style="width:auto">${k}</td><td class="num">${v.dispatched}</td><td class="num">${v.completed}</td><td class="num">${pct(v.rate)}</td></tr>`).join('')
      : '<tr><td colspan="4" class="empty">暂无数据</td></tr>';
  }

  // ---------------------------------------------------------------- 客户端异常
  const KIND_TEXT = { playback: '播放', synth: '合成', ws: '连接', report: '回报', other: '其他' };
  async function loadClientErrors() {
    const hours = $('errWindow').value;
    const t = state.currentTask;
    let summary = null, rows = [];
    try {
      const q = `?hours=${hours}` + (t ? `&task_id=${t.id}` : '');
      summary = await get('/client-errors/summary' + q);
      rows = await get('/client-errors?limit=50' + (t ? `&task_id=${t.id}` : ''));
    } catch (e) { summary = null; rows = []; }
    if (state.currentTask?.id !== t?.id) return;
    if (!summary) {
      $('errStats').innerHTML = '<div class="stat"><b>—</b><span>接口不可用</span></div>';
      $('errBody').innerHTML = '<tr><td colspan="5" class="empty">接口不可用</td></tr>';
      return;
    }
    const kinds = Object.entries(summary.by_kind || {}).sort((a, b) => b[1] - a[1]);
    const cells = [
      ['窗口内总数', summary.total],
      ['涉及类型', kinds.length || 0],
      ['记录条数', summary.rows],
      ['统计窗口', summary.window_hours + ' 小时'],
    ];
    $('errStats').innerHTML = cells.map(([k, v]) => `<div class="stat"><b>${v}</b><span>${k}</span></div>`).join('');
    $('errBody').innerHTML = rows.length ? rows.map((r) => `
      <tr>
        <td class="num" style="width:auto">${esc((r.updated_at || '').slice(0, 19).replace('T', ' '))}</td>
        <td>${esc(KIND_TEXT[r.kind] || r.kind)}</td>
        <td>${esc(r.source)}</td>
        <td class="num">${r.count}</td>
        <td>${esc(r.message)}</td>
      </tr>`).join('') : '<tr><td colspan="5" class="empty">窗口内没有客户端上报的异常</td></tr>';
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function roomLink(r) {
    if (!r.share_url) return '<span class="muted">仅登记了房间标识</span>';
    try {
      const u = new URL(r.share_url);
      if (!['https:','http:'].includes(u.protocol) || u.username || u.password) return '—';
      return '<a href="' + esc(u.href) + '" target="_blank" rel="noopener noreferrer">' + esc(u.href) + '</a>';
    } catch (_) { return '—'; }
  }

  // ---------------------------------------------------------------- WebSocket
  let wsRetry = 0;
  let wsTimer = null;
  function closeWs() {
    wsTaskId = null;
    skipAll();
    if (wsTimer) { clearTimeout(wsTimer); wsTimer = null; }
    const socket = ws; ws = null;
    if (socket) { try { socket.close(); } catch (e) {} }
    wsRetry = 0;
    $('wsPill').textContent = '未连接';
    $('wsPill').className = 'pill';
  }

  function connectWs(taskId) {
    if (ws && wsTaskId === taskId && ws.readyState <= 1) return;
    const old = ws; ws = null;
    if (old) { skipAll(); try { old.close(); } catch (e) {} }
    if (wsTimer) { clearTimeout(wsTimer); wsTimer = null; }
    wsTaskId = taskId;
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    // role=console：PC 控制台默认是出声端；一旦手机伴听页（role=monitor）连上来，
    // 服务端会把 SPEAK 改发给手机，这边就只收状态指令、不再本地出声。
    // 以前两端都收 SPEAK 又都播，同一句话从两个喇叭同时出来，
    // 听起来就是「左右声道速度不一致 + 轻微回声」。
    const role = isMobile && !mobileSound && viewerSupported ? 'viewer' : 'console';
    if (isMobile) { $('wsPill').textContent = '重连中'; $('wsPill').className = 'pill'; }
    const url = `${proto}://${location.host}${API}/ws/live/${taskId}?role=${role}&token=${encodeURIComponent(token)}`;
    const socket = new WebSocket(url); ws = socket;
    const current = () => ws === socket && wsTaskId === taskId;
    socket.onopen = () => {
      if (!current()) return;
      wsRetry = 0;
      $('wsPill').textContent = '已连接';
      $('wsPill').className = 'pill on';
    };
    socket.onclose = (ev) => {
      if (!current()) return;
      ws = null;
      skipAll();
      $('wsPill').textContent = '未连接';
      $('wsPill').className = 'pill';
      // 401/4401 不重连；其余按退避重连（服务重启、网络抖动）
      if (ev.code === 4401 || ev.code === 4404) return;
      reportClientError('ws', 'WebSocket 断开 code=' + ev.code, 'wsRetry=' + wsRetry + ' reason=' + (ev.reason || ''));
      if (wsTaskId !== taskId) return;
      if (wsRetry >= 8) return;
      const delay = Math.min(1000 * Math.pow(1.6, wsRetry), 15000);
      wsRetry++;
      if (isMobile) $('wsPill').textContent = '重连中';
      wsTimer = setTimeout(() => {
        if (wsTaskId === taskId && state.currentTask && (state.currentTask.status === 'running' || state.currentTask.status === 'paused')) connectWs(taskId);
      }, delay);
    };
    socket.onerror = () => { if (!current()) return; $('wsPill').textContent = '连接错误'; $('wsPill').className = 'pill'; };
    socket.onmessage = (ev) => {
      if (!current()) return;
      let m; try { m = JSON.parse(ev.data); } catch (e) { return; }
      handleCommand(m);
    };
  }

  function handleCommand(m) {
    if (m.type === 'SPEAK') {
      stopTaskPreview('已收到现场播报，试听已停止。');
      const p = m.payload || {};
      // answer_to 是「单独回答某条弹幕」的标记。插话不与主流程混读，
      // 在实时播报里显式标出「答 XX」，让人一眼看出这是回答而不是主流程话术。
      const answerTag = p.answer_to ? ` · 答 ${p.answer_to}` : '';
      pushFeed('speak', `${p.role === 'assistant' ? '助播' : '主播'} · ${triggerText(p.trigger)}${answerTag}`, p.text, p);
      // 主循环话术量大，允许单独关掉；插话与手动播报始终跟随「语音播报」开关
      const isMainLoop = p.trigger === 'always';
      const purpose = p.trigger === 'manual' ? 'manual' :
        (p.trigger === 'keyword' && (p.trace_id || p.answer_to) ? 'reply' : '');
      if ((!isMobile || mobileSound) && $('playVoice').checked && (!$('autoSpeak').checked ? !isMainLoop : true)) enqueueSpeak(p.text, m.cmd_id, m.task_id, p.audio_url, p.voice_id, p.piece, purpose, !!p.trace_id, p.tts_revision);
      refreshStats();
    } else if (m.type === 'DANMAKU') {
      // 已授权平台事件和人工输入分别标注，不把模拟弹幕当真实来源。
      const p = m.payload || {};
      if (p.msg_type === 'member' && p.source === 'authorized_push') {
        // 真实进场消息量太大，聚合展示，否则播报会被瞬间冲走。
        memberBuf.push(p.nickname || '观众');
        if (!memberTimer) memberTimer = setTimeout(flushMembers, 2500);
        return;
      }
      const label = { chat: '弹幕', member: '进场', follow: '关注', like: '点赞', gift: '礼物' }[p.msg_type] || (p.msg_type || '弹幕');
      // Only suppress delivery of the same event, never a different viewer's question
      // merely because its wording or first 40 characters match.
      if (p.msg_type === 'chat' && p.source === 'authorized_push') {
        const key = p.trace_id || m.cmd_id;
        if (typeof key === 'string' && key && key.length <= 80) {
          if (seenCaptureIds.has(key)) return;
          seenCaptureIds.add(key);
          if (seenCaptureIds.size > 256) seenCaptureIds.delete(seenCaptureIds.values().next().value);
        }
      }
      pushFeed('dm', `${label} · ${p.nickname || '观众'} · ${captureSourceName(p.source)}`, p.content || '');
    } else if (m.type === 'SWITCH_VOICE') {
      pushFeed('sys', '切换音色', m.payload.role === 'assistant' ? '切换到助播' : '切回主播');
    } else if (m.type === 'STOP_AUDIO') {
      // 服务端把出声权交给别的设备（手机伴听页接入、或伴听页断开后退回控制台）。
      // 旧设备不清队列的话，手里已经下发的音频会继续播完，和新设备叠成回声。
      skipAll();
    } else if (m.type === 'SKIP') {
      skipAll();
      pushFeed('sys', '跳过', '已跳过当前播报');
    } else if (m.type === 'REPORT') {
      const ev = (m.payload || {}).event;
      if (ev === 'stopped') skipAll();
      // 暂停只限制服务端自动调度；保留已下发播报与暂停时的手动插播。
      if (ev !== 'heartbeat' && ev !== 'pong') pushFeed('sys', '状态', JSON.stringify(m.payload));
      refreshStats();
    }
  }

  // 真实直播间里「进场」是海量背景噪声（实测 40 秒 200+ 条，约 3 条/秒），一条条插进
  // 实时播报会把真正要看的播报冲得看不见。两道处理：
  //   1) 按 2.5 秒一窗聚合成「进场 · 甲、乙、丙 等 N 位」；
  //   2) 若上一条进场还在列表尾部，就原地改写它，而不是再插一条——
  //      否则每 0.8 秒一条，播报照样被顶出可视区（实测就是这样）。
  let memberBuf = [];
  let memberTimer = null;
  let memberEl = null;
  function flushMembers() {
    memberTimer = null;
    if (!memberBuf.length) return;
    const n = memberBuf.length;
    const names = memberBuf.slice(0, 6).join('、');
    const text = n > 6 ? `${names} 等 ${n} 位` : names;
    memberBuf = [];
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, '0');
    const mm = String(now.getMinutes()).padStart(2, '0');
    const ss = String(now.getSeconds()).padStart(2, '0');
    // 只在它仍是最后一条时原地改写；中间插过别的播报就另起一条，保证时间顺序不乱
    if (memberEl && memberEl.isConnected && memberEl === feed.lastElementChild) {
      const t = memberEl.querySelector('.meta span');
      const m = memberEl.querySelector('.body');
      if (t) t.textContent = `${hh}:${mm}:${ss}`;
      if (m) m.textContent = `进场 · ${text} · 授权上报`;
      return;
    }
    memberEl = pushFeed('dm', `进场 · ${text} · 授权上报`, '');
  }

  // Per-task, bounded delivery identifiers; no viewer names or chat text.
  const seenCaptureIds = new Set();

  // 实时播报过滤：默认「全部」；只想看播报/弹幕时点上面的按钮。
  let feedFilter = 'all';
  function applyFeedFilter() {
    const box = $('feed');
    [...box.children].forEach((el) => {
      const isDm = el.classList.contains('dm');
      el.style.display = (feedFilter === 'all' || (feedFilter === 'dm') === isDm) ? '' : 'none';
    });
  }

  function pushFeed(kind, meta, body, payload) {
    const box = $('feed');
    const el = document.createElement('div');
    el.className = 'item ' + kind;
    const roleCls = payload && payload.role === 'assistant' ? 'assistant' : 'anchor';
    const roleLabel = payload && payload.role ? `<span class="badge ${roleCls}">${payload.role === 'assistant' ? '助播' : '主播'}</span>` : '';
    const degraded = payload && payload.degraded ? '<span class="badge degraded">降级</span>' : '';
    el.innerHTML = `<div class="meta"><span>${new Date().toLocaleTimeString('zh-CN', { hour12: false })}</span>${roleLabel}<span>${esc(meta)}</span>${degraded}</div><div class="body">${esc(body)}</div>`;
    box.appendChild(el);
    if (feedFilter !== 'all') applyFeedFilter();
    box.scrollTop = box.scrollHeight;
    while (box.children.length > 200) box.removeChild(box.firstChild);
    return el;
  }

  // ---------------------------------------------------------------- 串行播放：每条只有一个完成出口
  const speakQueue = [];
  let playbackGen = 0;
  let activePlayback = null;
  let audioEl = null;
  let draining = false;
  let lastStartedAt = 0;
  const STALE_MS = 45000;
  // 仅迁移后端本地音频；CDN（即使路径同为 /static/audio）保持原地址。
  function normUrl(u) {
    try {
      const x = new URL(u, location.origin);
      const local = x.origin === location.origin || /^(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])$/.test(x.hostname);
      if (local && x.pathname.startsWith('/static/audio/')) return location.origin + x.pathname + x.search + x.hash;
      return x.href;
    } catch (e) { return u; }
  }

  async function synth(text, voiceId, ctx) {
    const voiceQuery = voiceId == null ? '' : '&voice_id=' + encodeURIComponent(voiceId);
    const res = await fetch(API + '/audio/synthesize?text=' + encodeURIComponent(text) + voiceQuery, {
      method: 'POST', signal: ctx.controller.signal,
      headers: token ? { Authorization: 'Bearer ' + token } : {}
    });
    if (!res.ok) {
      reportClientError('synth', '合成失败 HTTP ' + res.status, text.slice(0, 200));
      throw new Error('合成失败 ' + res.status);
    }
    const j = await res.json();
    if (!ctx.valid() || ctx.controller.signal.aborted) throw new Error('已取消');
    if (!j.url) throw new Error('合成返回空地址');
    return normUrl(j.url);
  }

  // 延迟口径：从收到指令入队到本机播完的毫秒数，供服务端 /playback/metrics 统计。
  // 超过 10 分钟视为无效样本（休眠唤醒、时钟跳变），报 0 而不是污染分位数。
  const MAX_LATENCY_MS = 600000;
  function elapsedMs(startedAt) {
    if (typeof startedAt !== 'number' || !isFinite(startedAt)) return 0;
    const delta = Math.round(Date.now() - startedAt);
    if (delta <= 0 || delta > MAX_LATENCY_MS) return 0;
    return delta;
  }

  async function reportPlayed(cmdId, taskId, startedAt) {
    if (!cmdId || !taskId) return;
    const latency = elapsedMs(startedAt);
    try { await post(`/live/tasks/${taskId}/played?cmd_id=${encodeURIComponent(cmdId)}&latency_ms=${latency}`); }
    catch (e) {
      console.warn('[played] 本地完成回报失败', cmdId, e && e.message);
      reportClientError('report', '本地完成回报失败：' + (e && e.message || '未知错误'), '', cmdId);
    }
  }

  // 一条拥有一个完成出口，fallback 不提前释放队列；取消同时释放 await。
  function playOne(item) {
    return new Promise((resolve) => {
      const gen = playbackGen;
      let finished = false;
      let localStartReported = false;
      const identityAtStart = token;
      let phase = 'synth';
      let guard = null;
      let a = null;
      const ctx = { controller: new AbortController(), valid: () => !finished && gen === playbackGen };
      // smooth=true 时先淡出音量再暂停。硬切 pause 会在扬声器非零电平上留下台阶，
      // 听感就是"啪/滋"的爆音——跳过、被抢占、超时这些非正常结束最容易触发。
      // 用固定步数递减而不是按 Date.now() 算时长：手机/省电模式会把 Date.now 精度
      // 降到秒级，按时长算会让淡出拖很久甚至不结束。
      const cleanAudio = (smooth) => {
        clearTimeout(guard); guard = null;
        const node = a;
        if (!node) { if (audioEl === a) audioEl = null; return null; }
        node.onended = node.onerror = node.onplaying = node.ontimeupdate = null;
        node.onseeking = node.onpause = node.onwaiting = null;
        if (smooth && !node.paused && node.currentTime > 0) {
          const startVol = typeof node.volume === 'number' ? node.volume : 1;
          return new Promise((release) => {
            let step = 0;
            const tick = () => {
              step++;
              try { node.volume = Math.max(0, startVol * (1 - step / 8)); } catch (e) {}
              if (step >= 8) {
                try { node.pause(); node.src = ''; } catch (e) {}
                if (audioEl === node) audioEl = null;
                release();
              } else {
                setTimeout(tick, 6);
              }
            };
            setTimeout(tick, 6);
          });
        }
        try { node.pause(); node.src = ''; } catch (e) {}
        if (audioEl === a) audioEl = null;
        return null;
      };
      const done = (ok) => {
        if (finished) return;
        const valid = ctx.valid();
        finished = true;
        ctx.controller.abort();
        const fading = cleanAudio(!ok);
        const settle = () => {
          if (activePlayback === ctx) activePlayback = null;
          if (ok && valid) reportPlayed(item.cmdId, item.taskId, item.at);
          resolve();
        };
        if (fading) fading.then(settle); else settle();
      };
      ctx.cancel = () => done(false);
      activePlayback = ctx;
      // 不把话术交给浏览器的外部朗读服务：
      // 系统 TTS 音色与百炼不同、走系统默认输出不受 setSinkId 控制，
      // 混进直播间就是「杂声/串音」，还会 reportPlayed 冒充已播完。
      // 现在：尚未出声时最多重试一次（强制重新合成），仍失败就显性报错并放弃本句。
      let retried = false;
      let handlingFailure = false;
      let audioUrl = item.audioUrl;
      const fail = (where, err) => {
        reportClientError('playback', '播报失败（' + where + '），已停用系统朗读兜底：' + ((err && err.message) || '未知错误'), item.text.slice(0, 200), item.cmdId);
        pushFeed('sys', '播报失败', '本句未播出：' + item.text.slice(0, 18));
        done(false);
      };
      // 原生 onerror 与 play().catch 可能同一次失败都触发，必须只处理一次，
      // 否则第二次会落到重试新建的 audio 上被误判为「再次失败」。
      const failOrRetry = (err) => {
        if (!ctx.valid() || phase !== 'audio' || handlingFailure) return;
        handlingFailure = true;
        // 已经出声后失败：不重读全文，直接显性失败。
        if (retried || (a && a.currentTime > 0)) { fail('播放', err || (a && a.error) || new Error('audio error')); return; }
        retried = true;
        audioUrl = null;   // 预合成 URL 若本身损坏，重放同一个地址没有意义
        reportClientError('playback', '音频播放失败，重试一次（未出声，重新合成）', item.text.slice(0, 200), item.cmdId);
        phase = 'synth';
        cleanAudio();
        startAudio().catch((e) => fail('重试', e));
      };
      const startAudio = async () => {
        clearTimeout(guard); guard = null;
        handlingFailure = false;
        guard = setTimeout(() => { ctx.controller.abort(); fail('合成超时', new Error('synth timeout')); }, 20000);
        let url = audioUrl;
        if (url && item.audioRevision) {
          // Settings may have changed on a different device while this line was waiting.
          // This check never synthesizes or bills. Unversioned older servers retain their prepared URL.
          let rev = '';
          try {
            const r = await fetch(API + '/tts/revision', {cache: 'no-store', signal: ctx.controller.signal,
              headers: token ? {Authorization: 'Bearer ' + token} : {}});
            if (r.ok) rev = (await r.json()).tts_revision;
          } catch (_) {}
          if (!ctx.valid() || ctx.controller.signal.aborted) return;
          if (rev !== item.audioRevision) url = null;
        }
        // No text+voice URL alias: /synthesize already has a settings-aware, shared cache.
        if (!url) url = await synth(item.text, item.voiceId, ctx);
        if (!ctx.valid() || phase !== 'synth') return;
        clearTimeout(guard);
        phase = 'audio';
        a = new Audio(normUrl(url)); audioEl = a;
        // 必须在 play() 之前切输出设备，否则开头那几十毫秒会从默认设备漏出去。
        try { await applySink(a); }
        catch (e) { if (ctx.valid()) fail('输出设备未确认', e); return; }
        if (!ctx.valid() || phase !== 'audio') return;
        guard = setTimeout(() => { if (ctx.valid() && phase === 'audio') fail('播放超时', new Error('audio timeout')); }, Math.max(20000, item.text.length * 500 + 12000));
        const node = a;
        const current = () => ctx.valid() && phase === 'audio' && a === node;
        if (item.trackStart && item.cmdId && item.taskId) {
          let playingAt = null;
          node.onplaying = () => { if (current()) playingAt = node.currentTime; };
          node.onpause = node.onwaiting = node.onseeking = () => { playingAt = null; };
          node.ontimeupdate = () => {
            if (localStartReported || !current() || token !== identityAtStart ||
                !Number.isFinite(playingAt) || !Number.isFinite(node.currentTime) ||
                node.paused || node.seeking || node.muted || node.volume === 0 || node.currentTime <= playingAt) return;
            localStartReported = true; // one per command even after audio retry
            const ms = elapsedMs(item.at);
            // Best-effort telemetry. Playback never waits; old servers may lack this route.
            post('/live/tasks/' + item.taskId + '/first-frame?cmd_id=' + encodeURIComponent(item.cmdId) +
              '&latency_ms=' + ms + '&client_source=web_console').catch(() => {});
          };
        }
        node.onended = () => { if (current()) done(true); };
        node.onerror = () => { if (current()) failOrRetry(node.error || new Error('audio error')); };
        Promise.resolve(node.play()).catch((e) => { if (current()) failOrRetry(e); });
      };
      startAudio().catch((e) => {
        if (!ctx.valid()) return;
        if (retried || handlingFailure) { fail('合成', e); return; }
        handlingFailure = true;
        retried = true;
        audioUrl = null;
        reportClientError('synth', '合成失败，重试一次', item.text.slice(0, 200), item.cmdId);
        phase = 'synth';
        startAudio().catch((e2) => fail('重试', e2));
      });
    });
  }

  function cancelPlayback() {
    playbackGen++;
    speakQueue.length = 0;
    if (activePlayback) activePlayback.cancel();
    draining = false;
  }

  function noteReplyDrop(item, reason) {
    const msg = reason === 'queue_full' ? '待播回答已满（6条），未在本机播放这条回答。' : '回答已过期，未在本机播放。';
    pushFeed('sys', '回答未播', msg);
    // Local only: another client may have heard it. Do not roll back a global
    // dedup window or claim an audience failed to hear it.
    reportClientError('report', msg, reason, item.cmdId);
  }

  function enqueueSpeak(text, cmdId, taskId, audioUrl, voiceId, piece, purpose = '', trackStart = false, audioRevision = '') {
    if (!text) return;
    const route = pcRoute.snapshot();
    if (route.mode !== 'off' && (!route.good || !route.paired)) {
      setDeskFeedback('本句未播放。' + pcRoute.message(), true); return;
    }
    const item = { text, cmdId, taskId: taskId || wsTaskId, audioUrl, voiceId,
      at: Date.now(), piece: !!piece, purpose, audioRevision, trackStart: !!trackStart };
    // Never interrupt the current sentence. A question or operator insertion
    // is a commitment, unlike a replaceable main narration. Keep them FIFO.
    const protectedItem = p => p.purpose === 'reply' || p.purpose === 'manual';
    if (!piece) {
      for (let i = speakQueue.length - 1; i >= 0; i--) {
        const q = speakQueue[i];
        if (q.purpose === 'reply' && item.at - q.at > STALE_MS) {
          speakQueue.splice(i, 1); noteReplyDrop(q, 'queue_expired');
        } else if (draining && item.at - lastStartedAt < 1200 && !q.piece && !protectedItem(q)) {
          speakQueue.splice(i, 1); // existing collapse policy for replaceable narration only
        }
      }
      if (speakQueue.filter(p => !p.piece).length >= 6) {
        const drop = speakQueue.findIndex(p => !p.piece && !protectedItem(p));
        if (drop >= 0) {
          speakQueue.splice(drop, 1);
          pushFeed('sys', '丢弃', '排队过长，跳过一条普通播报。');
        } else {
          if (purpose === 'reply') noteReplyDrop(item, 'queue_full');
          else pushFeed('sys', '未排入本机播放', '已有6条回答或人工插播等待播放。');
          return;
        }
      }
    }
    const next = protectedItem(item) ? speakQueue.findIndex(p => !protectedItem(p)) : -1;
    if (next < 0) speakQueue.push(item); else speakQueue.splice(next, 0, item);
    drainQueue();
  }
  async function drainQueue() {
    if (draining) return;
    const gen = playbackGen;
    draining = true;
    while (gen === playbackGen && speakQueue.length) {
      const item = speakQueue.shift();
      if (!item.piece && Date.now() - item.at > STALE_MS) {
        if (item.purpose === 'reply') noteReplyDrop(item, 'queue_expired');
        else pushFeed('sys', '丢弃', '过期未播：' + item.text.slice(0, 18));
        continue;
      }
      lastStartedAt = Date.now();
      await playOne(item);
    }
    if (gen === playbackGen) draining = false;
  }
  function skipAll() { cancelPlayback(); }
  const stopAll = skipAll;
  $('playVoice').addEventListener('change', () => { if (!$('playVoice').checked) skipAll(); renderTaskPreviews(); });

  // ---------------------------------------------------------------- 事件：任务
  $('taskSelect').addEventListener('change', async () => {
    const id = parseInt($('taskSelect').value, 10);
    const previous = state.currentTask;
    if (previous && previous.id !== id && (previous.status === 'running' || previous.status === 'paused') && $('playVoice').checked && (!isMobile || mobileSound)
        && !window.confirm('切换后本页将停止收听「' + (previous.name || '当前任务') + '」，但不会结束它的服务端播报。确定切换？')) {
      $('taskSelect').value = String(previous.id); return;
    }
    state.currentTask = state.tasks.find((t) => t.id === id) || null;
    // 切换任务先断开旧订阅，否则旧任务订阅端会一直堆积、继续收它的播报
    closeWs();
    skipAll();
    clearTaskView(); renderDesk(); loadAlerts();
    if (state.currentTask && (state.currentTask.status === 'running' || state.currentTask.status === 'paused')) connectWs(id);
    fillTaskCfg(state.currentTask);
    await refreshStats();
    await loadLogs();
    // 场次是按任务归属的，换任务必须换列表，否则看的是上一个任务的未答
    await loadUnanswered();
  });

  async function refreshTaskPicker() {
    try {
      await loadRooms();
      await loadTasks();
      await loadScripts();
      const checking = taskCreateNeedsCheck;
      if (checking) {
        taskCreateNeedsCheck = false; $('newTaskErr').textContent = ''; $('newTaskErr').hidden = true; renderDesk();
      }
      setDeskFeedback(checking ? '任务列表已刷新。请先核对是否已有同名任务，再决定是否重新创建。' : '任务已刷新。');
      if (checking) $('taskSelect').focus({preventScroll:true});
      await loadAlerts();
    } catch (e) { setDeskFeedback('刷新失败：' + e.message, true); }
  }
  $('btnRefreshTasks').addEventListener('click', refreshTaskPicker);
  $('btnReloadLogs').addEventListener('click', () => loadLogs().then(() => toast('已刷新')));
  $('btnReloadMetrics').addEventListener('click', () => loadMetrics().then(() => toast('已刷新')));
  $('btnReloadUnans').addEventListener('click', () => loadUnanswered().then(() => toast('已刷新')));
  $('unansSession').addEventListener('change', () => loadUnanswered());
  $('metricsWindow').addEventListener('change', () => loadMetrics());
  $('btnReloadErrors').addEventListener('click', () => loadClientErrors().then(() => toast('已刷新')));
  $('errWindow').addEventListener('change', () => loadClientErrors());
  $('btnReloadScripts').addEventListener('click', () => loadScripts().then(() => toast('已刷新')));
  $('btnReloadAlerts').addEventListener('click', loadAlerts);

  $('btnPrefetch').addEventListener('click', async () => {
    const btn = $('btnPrefetch');
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = '合成中...';
    try {
      const q = roomQuery(scope);
      const r = await post('/scripts/prefetch' + q);
      toast(`预合成完成：新增 ${r.created}，已存在 ${r.skipped}，失败 ${r.failed}`);
      refreshPrefetch();
    } catch (e) {
      toast('预合成失败：' + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  });
  // ---------------------------------------------------------------- 健康告警
  const ALERT_LEVEL_TEXT = { ok: '正常', info: '提示', warn: '注意', critical: '严重' };
  const ALERT_LEVEL_CLASS = { ok: 'ok', info: 'muted', warn: 'warn', critical: 'err' };

  function alertRow(a) {
    const div = document.createElement('div');
    div.className = 'alert-row ' + (ALERT_LEVEL_CLASS[a.level] || '');
    const head = document.createElement('div');
    head.className = 'alert-head';
    const badge = document.createElement('span');
    badge.className = 'pill ' + (ALERT_LEVEL_CLASS[a.level] || '');
    badge.textContent = ALERT_LEVEL_TEXT[a.level] || a.level;
    head.appendChild(badge);
    head.appendChild(document.createTextNode(a.title));
    div.appendChild(head);
    const body = document.createElement('div');
    body.className = 'muted alert-detail';
    body.textContent = a.detail;
    div.appendChild(body);
    const code = document.createElement('div');
    code.className = 'muted alert-code';
    code.textContent = 'code=' + a.code;
    div.appendChild(code);
    return div;
  }

  async function loadAlerts() {
    const t = state.currentTask;
    const q = '?minutes=60' + (t ? '&task_id=' + t.id : '');
    try {
      const r = await get('/alerts' + q);
      if (state.currentTask?.id !== t?.id) return;
      const lv = $('alertLevel');
      lv.textContent = ALERT_LEVEL_TEXT[r.level] || r.level;
      lv.className = 'pill ' + (ALERT_LEVEL_CLASS[r.level] || '');
      $('alertSummary').textContent = r.count ? `${r.count} 条待处理` : '暂无异常';
      const box = $('alertList');
      box.innerHTML = '';
      if (!r.alerts.length) {
        const p = document.createElement('p');
        p.className = 'muted';
        p.textContent = '最近 60 分钟没有检测到告警记录。';
        box.appendChild(p);
        return;
      }
      r.alerts.forEach((a) => box.appendChild(alertRow(a)));
    } catch (e) {
      if (state.currentTask?.id !== t?.id) return;
      $('alertLevel').textContent = '未确认'; $('alertLevel').className = 'pill';
      $('alertSummary').textContent = '无法读取异常，请点击刷新。';
      $('alertList').innerHTML = '';
    }
  }

  let orphanPending = 0;  $('btnOrphans').addEventListener('click', async () => {
    const btn = $('btnOrphans');
    // 删除不可逆，用「按钮第二次点击确认」而不是弹窗：不打断页面，也便于自动化测试
    if (!orphanPending) {
      btn.disabled = true;
      try {
        const r = await get('/audio/orphans?keep_days=7');
        if (!r.orphans) {
          $('orphanSummary').textContent = `无孤儿文件（扫了 ${r.scanned} 个）`;
          return;
        }
        const mb = (r.bytes / 1048576).toFixed(1);
        orphanPending = r.orphans;
        $('orphanSummary').textContent = `${r.orphans} 个孤儿 · ${mb} MB`;
        btn.textContent = `确认删除 ${r.orphans} 个`;
      } catch (e) {
        toast('检查孤儿音频失败：' + e.message, true);
      } finally {
        btn.disabled = false;
      }
      return;
    }
    btn.disabled = true;
    try {
      const d = await post('/audio/orphans/purge?keep_days=7');
      toast(`已删除 ${d.removed} 个，释放 ${(d.bytes / 1048576).toFixed(1)} MB`);
      $('orphanSummary').textContent = `已清理 ${d.removed} 个`;
    } catch (e) {
      toast('清理孤儿音频失败：' + e.message, true);
    } finally {
      orphanPending = 0;
      btn.textContent = '检查孤儿音频';
      btn.disabled = false;
    }
  });

  // 实时播报过滤按钮
  $('feedFilter').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-feed]');
    if (!btn) return;
    feedFilter = btn.dataset.feed;
    [...$('feedFilter').querySelectorAll('button')].forEach((b) => {
      b.classList.toggle('active', b === btn); b.setAttribute('aria-pressed', String(b === btn));
    });
    applyFeedFilter();
  });

  $('btnClearFeed').addEventListener('click', () => { $('feed').innerHTML = ''; });

  function openTaskComposer() {
    const box = $('newTaskBox');
    if ($('btnNewTask').disabled || box.open) return;
    taskPreviewConsent = false; stopTaskPreview();
    box.showModal();
    $('newTaskName').focus();
  }
  function closeTaskComposer() {
    taskPreviewConsent = false; stopTaskPreview();
    $('newTaskBox').close();
    if (!$('btnNewTask').disabled) $('btnNewTask').focus({preventScroll:true});
  }
  $('btnNewTask').addEventListener('click', openTaskComposer);
  $('btnCloseTask').addEventListener('click', () => {
    closeTaskComposer();
    if (taskCreateNeedsCheck) refreshTaskPicker();
  });
  $('newTaskBox').addEventListener('cancel', e => {
    e.preventDefault();
    if (!createBusy) closeTaskComposer();
  });
  $('btnAddRoomForTask').addEventListener('click', () => {
    closeTaskComposer();
    navigate('rooms','roomUrl');
    returnToTaskAfterRoom = true;
  });
  $('copyTaskConfig').addEventListener('change', () => {
    setComposerVoices($('copyTaskConfig').checked ? state.currentTask : null);
  });
  $('newTaskForm').addEventListener('submit', async e => {
    e.preventDefault();
    const roomId = parseInt($('newTaskRoom').value, 10);
    if (!roomId || !workspaceLoaded || !roomsKnown || commandBusy || captureBusy || createBusy || taskCreateNeedsCheck) return;
    const current = state.currentTask, currentIdentity = token;
    const copy = current && $('copyTaskConfig').checked;
    const payload = {room_id:roomId, name:$('newTaskName').value.trim() || ('任务 ' + new Date().toLocaleString('zh-CN'))};
    if (copy) Object.assign(payload, {industry:current.industry || '通用', schedule_config:current.schedule_config || {}});
    for (const [field, key] of [['newTaskAnchorVoice','anchor_voice_id'], ['newTaskAssistantVoice','assistant_voice_id']]) {
      const select = $(field);
      if (!select) { if (copy) payload[key] = current[key] ?? null; continue; }
      if (copy || select.value) payload[key] = select.value ? Number(select.value) : null;
    }
    $('newTaskErr').hidden = true; $('newTaskErr').textContent = '';
    createBusy = true; renderDesk();
    let created = false;
    try {
      await post('/live/tasks', payload);
      created = true;
      if (token !== currentIdentity) return;
      // 只创建，不切任务、不重建当前订阅。首次使用时 loadTasks 自然选中首场。
      $('newTaskName').value = ''; $('copyTaskConfig').checked = false; setComposerVoices(null); closeTaskComposer();
      await loadTasks(); await loadAlerts();
      if (token !== currentIdentity) return;
      const onAir = current && ['running','paused'].includes(state.currentTask?.status);
      setDeskFeedback(current ? (onAir ? '新任务已保存，当前播报未切换。' : '新任务已保存，当前任务未切换。') + '可在上方任务列表查看。' : '任务已创建，尚未开始播报。');
      const box = $('deskFeedback').getBoundingClientRect();
      if (box.top < document.querySelector('.desk-head').getBoundingClientRect().bottom || box.bottom > innerHeight) {
        $('deskFeedback').scrollIntoView({block:'center'});
      }
    } catch (e) {
      if (token !== currentIdentity) return;
      if (created) setDeskFeedback('任务已创建，请勿重建。刷新列表失败：' + e.message, true);
      else {
        taskCreateNeedsCheck = !(e.status >= 400 && e.status < 500 && e.status !== 408);
        $('newTaskErr').textContent = taskCreateNeedsCheck ? '创建结果未确认：' + e.message + '。输入已保留，请先返回并刷新任务核对。'
          : '未能创建：' + e.message + '。输入已保留。';
        $('newTaskErr').hidden = false;
      }
    } finally {
      createBusy = false; renderDesk();
      if (created && token === currentIdentity) $('btnNewTask').focus({preventScroll:true});
    }
  });

  $('btnSaveTaskCfg').addEventListener('click', async () => {
    const t = state.currentTask;
    if (!t) return toast('请先选择任务', true);
    try {
      if (['running','paused'].includes(t.status) && !window.confirm('将新设置应用到「' + (t.name || '当前任务') + '」后续播报，确定保存？')) return;
      const body = readTaskCfg((state.currentTask && state.currentTask.schedule_config) || null);
      await patch('/live/tasks/' + t.id, body);
      await loadTasks();
      $('taskCfgStatus').textContent = '已保存 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false });
      toast('设置已保存');
    } catch (e) { toast(e.message, true); }
  });

  // 只分享任务标识；接收方需在同一自建服务上用自己的设备登录。
  $('btnPhoneListen').addEventListener('click', () => {
    if (!state.currentTask) return toast('请先选择任务', true);
    const url = new URL(API + '/listen',location.origin);
    url.searchParams.set('tid', String(state.currentTask.id));
    $('phoneListenUrl').value=url.href; $('phoneListenBox').style.display='flex';
    if (['127.0.0.1','localhost','[::1]'].includes(url.hostname)) toast('当前是本机地址；手机请改用同一服务的可访问域名登录。');
  });
  $('btnCopyListen').addEventListener('click', async () => {
    const el = $('phoneListenUrl');
    if (!el.value) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(el.value);
      else {
        el.focus(); el.select();
        if (isMobile) {
          el.setSelectionRange(0, el.value.length);
          toast('请长按选中的链接复制');
          return;
        }
        document.execCommand('copy');
      }
      toast('链接已复制');
    } catch (e) {
      el.focus(); el.select();
      if (isMobile) el.setSelectionRange(0, el.value.length);
      toast(isMobile ? '请长按选中的链接复制' : '请手动复制选中的链接');
    }
  });

  async function taskAction(action) {
    const t = state.currentTask;
    if (!t) return toast('请先选择任务', true);
    if (commandBusy || captureBusy) return;
    if (action === 'stop' && !window.confirm('结束「' + (t.name || '当前任务') + '」的播报，同时停止本任务的弹幕采集？不会关闭平台直播。')) return;
    const labels = {start:'开始播报', pause:'暂停播报', resume:'继续播报', stop:'结束播报'};
    commandBusy = true; renderDesk(); setDeskFeedback('正在' + labels[action] + '…');
    let accepted = false;
    try {
      if (['start','resume'].includes(action) && pcRoute.snapshot().mode !== 'off') {
        try { await pcRoute.preflight(); }
        catch (e) { if (state.currentTask?.id === t.id) setDeskFeedback('未发送播报指令：' + e.message, true); return; }
        if (state.currentTask?.id !== t.id) return;
      }
      const base = '/live/tasks/' + t.id + '/';
      const result = action === 'start'
        ? await post(base + 'start-with-library', {room_id:libraryDraft.room_id, include_shared:libraryDraft.include_shared})
        : await post(base + action);
      accepted = true;
      if (state.currentTask?.id !== t.id) return;
      ++deskRevision;
      state.currentTask = result;
      if (action === 'start' || action === 'resume') connectWs(t.id);
      if (action === 'stop') { closeWs(); captureReceipt = {taskId:t.id, collecting:false}; renderCapture(null); }
      setDeskFeedback({start:'已开始播报。',pause:'已暂停自动播报，已下发的音频可能仍在播放。',resume:'已继续播报。',stop:'本场播报已结束，可在场后复盘查看记录。'}[action]);
      await loadTasks();
    } catch (e) {
      if (state.currentTask?.id === t.id) setDeskFeedback((accepted ? '操作已收到回执，刷新状态失败：' : '未确认操作结果，请先刷新任务：') + e.message, true);
    } finally { commandBusy = false; renderDesk(); }
  }
  $('btnStart').addEventListener('click', () => taskAction('start'));
  $('btnPause').addEventListener('click', () => taskAction('pause'));
  $('btnResume').addEventListener('click', () => taskAction('resume'));
  $('btnStop').addEventListener('click', () => taskAction('stop'));

  // 「启动」只跑话术，不连直播间；平台推流、授权弹幕接收分别操作。
  async function collectorAction(action) {
    const t = state.currentTask;
    if (!t) return toast('请先选择任务', true);
    if (commandBusy || captureBusy) return;
    if (action === 'stop' && !window.confirm('断开「' + (t.name || '当前任务') + '」的弹幕采集？自动播报会继续。')) return;
    captureBusy = true; renderDesk();
    const btn = action === 'start' ? $('btnGoLive') : $('btnEndLive');
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = action === 'start' ? '连接中…' : '断开中…';
    try {
      const r = await post(`/live/tasks/${t.id}/collector/${action}`);
      if (state.currentTask?.id !== t.id) return;
      if (!r.ok || (action === 'stop' && r.collecting === true)) {
        setDeskFeedback(r.message && !r.ok ? r.message : '接收仍开启，请核对后重试。', true);
      } else {
        if (action === 'stop') discardKey();
        if (typeof r.collecting === 'boolean') captureReceipt = {taskId:t.id, collecting:r.collecting};
        renderCapture(null);
        setDeskFeedback(r.message || (action === 'start' ? '已启动采集，等待已授权的数据源投递。' : '已断开弹幕连接。'));
      }
      if (action === 'start' && r.ok) connectWs(t.id);
      await refreshStats();
    } catch (e) { if (state.currentTask?.id === t.id) setDeskFeedback('弹幕操作未确认：' + e.message, true); }
    finally { captureBusy = false; btn.textContent = label; renderDesk(); }
  }
  $('btnGoLive').addEventListener('click', () => collectorAction('start'));
  $('btnEndLive').addEventListener('click', () => collectorAction('stop'));

  // ---------------------------------------------------------------- 事件：手动控制
  $('btnSpeak').addEventListener('click', async () => {
    const t = state.currentTask;
    const text = $('manualText').value.trim();
    if (!t) return toast('请先选择任务', true);
    if (!text) return toast('请输入播报内容', true);
    try {
      const r = await post(`/live/tasks/${t.id}/speak`, { text, role: 'anchor' });
      if (!r.delivered && state.currentTask?.id === t.id) setDeskFeedback('没有客户端接收插播，文字已保留。请检查指令连接。', true);
      if (r.delivered && state.currentTask?.id === t.id && $('manualText').value.trim() === text) $('manualText').value = '';
      if (r.delivered && state.currentTask?.id === t.id) setDeskFeedback('插播已下发，不代表观众已听到。');
    } catch (e) { toast(e.message, true); }
  });

  $('btnSkip').addEventListener('click', async () => {
    const t = state.currentTask;
    if (!t) return toast('请先选择任务', true);
    skipAll();  // 本地也要停：服务端 SKIP 只告诉调度器跳过，客户端正在播的得自己掐
    try { await post(`/live/tasks/${t.id}/skip`); } catch (e) { toast(e.message, true); }
  });

  $('btnAiGen').addEventListener('click', async () => {
    try {
      const r = await post('/ai/live-copy/generate', { industry: '通用', role: 'anchor', trigger: 'always', max_candidates: 3 });
      $('manualText').value = r.candidates[0] || '';
      toast(r.degraded ? '已降级生成（AI 未配置）' : '已生成');
    } catch (e) { toast(e.message, true); }
  });

  $('btnSendDm').addEventListener('click', sendDanmaku);
  $('dmText').addEventListener('keydown', (e) => { if (e.key === 'Enter') sendDanmaku(); });

  async function sendDanmaku() {
    const t = state.currentTask;
    if (!t) return toast('请先选择任务', true);
    const type = $('dmType').value;
    const nick = $('dmNick').value.trim() || '观众';
    const content = $('dmText').value.trim() || (type === 'chat' ? '多少钱' : '');
    try {
      const r = await post(`/live/tasks/${t.id}/messages`, {
        items: [{ msg_id: 'web-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8), msg_type: type, nickname: nick, content, ts: Date.now() / 1000, meta: {source:'simulated'} }],
      });
      pushFeed('dm', `${typeLabel(type)} · ${nick}`, content || typeLabel(type));
      $('dmText').value = '';
      if (r.duplicated) toast('重复消息已忽略', true);
    } catch (e) { toast(e.message, true); }
  }

  function typeLabel(t) {
    return { chat: '弹幕', member: '进场', follow: '关注', like: '点赞', gift: '礼物' }[t] || t;
  }

  $('btnBurst').addEventListener('click', async () => {
    const t = state.currentTask;
    if (!t) return toast('请先选择任务', true);
    const nick = $('dmNick').value.trim() || '观众';
    const items = [];
    for (let i = 0; i < 10; i++) {
      items.push({
        msg_id: 'burst-' + Date.now() + '-' + i,
        msg_type: 'chat',
        nickname: nick + i,
        content: ['多少钱', '有优惠吗', '什么时候发货', '支持退换吗', '已下单'][i % 5],
        ts: Date.now() / 1000,
        meta: {},
      });
    }
    try {
      const r = await post(`/live/tasks/${t.id}/messages`, { items });
      pushFeed('dm', '批量弹幕', `发送 ${items.length} 条，接受 ${r.accepted} 条`);
    } catch (e) { toast(e.message, true); }
  });

  // ---------------------------------------------------------------- 事件：话术
  $('scriptRooms').addEventListener('click', e => {
    const button = e.target.closest('[data-scope]');
    if (button && button.dataset.scope !== scope) chooseScope(button.dataset.scope);
  });
  $('scriptSearch').addEventListener('input', () => { state.picked = []; renderScripts(); });
  $('moveTarget').addEventListener('change', () => { disarmBulkDelete(); syncBulkBar(); });
  $('btnMove').addEventListener('click', async () => {
    const select = $('moveTarget'), target = select.value;
    if (!target || moving) return;
    const items = state.scripts.filter(s => state.picked.includes(s.id) && ownerKey(s) !== target)
      .map(({id, room_id}) => ({id, room_id}));
    if (!items.length) return toast('所选话术已在这个分类中');
    if (items.length > 500) return toast('每次最多移动 500 条，请分批选择', true);
    if ($('btnMove').textContent === '移动') {
      disarmBulkDelete();
      $('btnMove').textContent = '确认移动';
      $('bulkHint').textContent = `将 ${items.length} 条移至「${select.selectedOptions[0].text}」。` +
        (target === 'shared' ? '各直播间均可选用这些通用话术。' : '只有选用该话术库的任务才会使用这些话术。');
      return;
    }
    moving = true;
    syncBulkBar();
    disarmBulkDelete();
    try {
      const r = await post('/scripts/move', {items, room_id: roomNumber(target)});
      state.picked = [];
      toast(`已移动 ${r.moved} 条话术`);
      await loadScripts();
      refreshPrefetch();
    } catch (err) { toast(err.message, true); }
    finally { moving = false; syncBulkBar(); }
  });

  // 文档导入：解析预览 → 勾选 → 提交
  let impItems = [];
  let impDupFlags = [];
  let importVersion = 0;
  function resetImport() {
    ++importVersion;
    impItems = []; impDupFlags = []; prunePending = [];
    $('impBox').hidden = $('pruneBox').hidden = true;
    $('impList').textContent = $('pruneList').textContent = '';
    $('impSummary').textContent = $('pruneSummary').textContent = '';
  }
  $('impRoom').addEventListener('change', resetImport);
  $('impFile').addEventListener('change', resetImport);

  function renderImp() {
    const dupSet = new Set(impDupFlags);
    $('impList').innerHTML = impItems.map((it, i) => {
      const dup = dupSet.has(i);
      const meta = [it.role === 'assistant' ? '助播' : '主播', triggerText(it.trigger)];
      if (it.keywords && it.keywords.length) meta.push('KW:' + it.keywords.join('/'));
      if (it.priority) meta.push('P' + it.priority);
      if (dup) meta.push('已存在');
      return `<div class="imp-row${dup ? ' dup' : ''}">
        <input type="checkbox" data-i="${i}" ${dup ? '' : 'checked'}>
        <div class="imp-text">${esc(it.text)}</div>
        <div class="imp-meta">${esc(meta.join(' · '))}</div>
      </div>`;
    }).join('');
  }

  $('btnImpParse').addEventListener('click', async () => {
    const f = $('impFile').files && $('impFile').files[0];
    if (!f) return toast('请先选择文件', true);
    const roomId = $('impRoom').value;
    if (!roomId) return toast('请选择文档导入分类', true);
    resetImport();
    const version = importVersion;
    const fd = new FormData();
    fd.append('file', f);
    const url = '/scripts/import/preview' + roomQuery(roomId);
    $('impSummary').textContent = '解析中…';
    try {
      const resp = await fetch(API + url, { method: 'POST', headers: { Authorization: 'Bearer ' + token }, body: fd });
      const d = await resp.json();
      if (!resp.ok) throw new Error(d.detail || ('HTTP ' + resp.status));
      // 服务端只给出已存在条数，这里按文本再标一次，便于逐条取消勾选
      const existing = new Set((await get('/scripts' + roomQuery(roomId))).map((s) => s.text.trim()));
      if (version !== importVersion) return;
      impItems = d.items || [];
      impDupFlags = impItems.map((it, i) => (existing.has(it.text.trim()) ? i : -1)).filter((i) => i >= 0);
      const parts = [`格式 ${d.fmt}`, `原始 ${d.total_lines} 行`, `可导入 ${d.parsed} 条`];
      // 版式判定放在最前面：先告诉人「这份文档被当成什么」，再看条数。
      // 识别错了（正文区 0 块、大半进了主播自用章节）当场就能看出来，不用翻排除清单去猜。
      const lyt = d.layout || {};
      if (lyt.kind) {
        const rc = lyt.region_counts || {};
        const segs = Object.keys(rc).filter((k) => rc[k]).map((k) => `${k} ${rc[k]} 块`);
        parts.unshift('识别为' + lyt.kind + (segs.length ? '：' + segs.join('、') : ''));
      }
      if (d.duplicates_in_file) parts.push(`文件内重复 ${d.duplicates_in_file} 条`);
      if (d.already_exists) parts.push(`已存在 ${d.already_exists} 条`);
      $('impSummary').textContent = parts.join(' · ') + (d.warnings && d.warnings.length ? ' · ' + d.warnings.join('；') : '');
      $('impBox').hidden = impItems.length === 0;
      $('impAll').checked = true;
      renderImp();
      if (!impItems.length) toast('没有解析出可用话术', true);
    } catch (e) {
      if (version !== importVersion) return;
      $('impSummary').textContent = '';
      toast(e.message, true);
    }
  });

  $('impAll').addEventListener('change', () => {
    const on = $('impAll').checked;
    const dupSet = new Set(impDupFlags);
    $('impList').querySelectorAll('input[type="checkbox"]').forEach((cb) => {
      const i = parseInt(cb.dataset.i, 10);
      cb.checked = on && !dupSet.has(i);
    });
  });

  // 重跑导入：先干跑拿清单给人看，确认了才真替换
  let prunePending = [];

  function renderPrune(d) {
    prunePending = d.items || [];
    $('pruneList').innerHTML = prunePending.map((it) => `<div class="imp-row dup">
      <div class="imp-text">${esc(it.text)}</div>
      <div class="imp-meta">${esc(it.reason || '')}</div>
    </div>`).join('');
    $('pruneSummary').textContent = d.dry_run
      ? `这份文档此前导进去的 ${d.total} 条会被替换成 ${d.will_create} 条正文，确认后执行（下面最多显示 200 条）`
      : `已删旧条目 ${d.deleted} 条，写入正文 ${d.created} 条`;
    $('pruneBox').hidden = false;
    $('btnPruneDo').disabled = !d.dry_run || !d.total;
  }

  async function pruneCall(dryRun) {
    const f = $('impFile').files && $('impFile').files[0];
    if (!f) throw new Error('请先选择文件');
    const roomId = $('impRoom').value;
    if (!roomId) throw new Error('请选择文档导入分类');
    const fd = new FormData();
    fd.append('file', f);
    const url = '/scripts/import/reimport?dry_run=' + (dryRun ? 'true' : 'false') + roomQuery(roomId).replace('?', '&');
    const resp = await fetch(API + url, { method: 'POST', headers: { Authorization: 'Bearer ' + token }, body: fd });
    const d = await resp.json();
    if (!resp.ok) throw new Error(d.detail || ('HTTP ' + resp.status));
    return d;
  }

  $('btnImpPrune').addEventListener('click', async () => {
    resetImport();
    const version = importVersion;
    $('pruneSummary').textContent = '检查中…';
    try {
      const result = await pruneCall(true);
      if (version === importVersion) renderPrune(result);
    } catch (e) {
      if (version !== importVersion) return;
      $('pruneSummary').textContent = '';
      toast(e.message, true);
    }
  });

  $('btnPruneDo').addEventListener('click', async () => {
    if ($('pruneBox').hidden || !prunePending.length) return;
    const version = importVersion;
    $('btnPruneDo').disabled = true;
    try {
      const d = await pruneCall(false);
      if (version === importVersion) renderPrune(d);
      toast(`已删 ${d.deleted} 条，写入 ${d.created} 条`);
      await loadScripts();
    } catch (e) {
      if (version === importVersion) $('btnPruneDo').disabled = false;
      toast(e.message, true);
    }
  });

  $('btnPruneCancel').addEventListener('click', () => {
    $('pruneBox').hidden = true;
    $('pruneList').innerHTML = '';
    prunePending = [];
  });

  $('btnImpCancel').addEventListener('click', () => {
    resetImport();
    $('impFile').value = '';
  });

  $('btnImpCommit').addEventListener('click', async () => {
    const picked = [];
    $('impList').querySelectorAll('input[type="checkbox"]').forEach((cb) => {
      if (cb.checked) picked.push(impItems[parseInt(cb.dataset.i, 10)]);
    });
    if (!picked.length) return toast('请至少勾选一条', true);
    const roomId = $('impRoom').value;
    if (!roomId) return toast('请选择文档导入分类', true);
    const version = importVersion;
    try {
      const r = await post('/scripts/import/commit', {
        items: picked,
        room_id: roomNumber(roomId),
        default_role: $('impRole').value,
        default_trigger: $('impTrigger').value,
      });
      const msg = [`导入 ${r.created} 条`];
      if (r.skipped_existing) msg.push(`跳过已存在 ${r.skipped_existing} 条`);
      if (r.skipped_invalid) msg.push(`跳过无效 ${r.skipped_invalid} 条`);
      toast(msg.join('，'));
      if (version === importVersion) {
        resetImport();
        $('impFile').value = '';
      }
      await loadScripts();
    } catch (e) { toast(e.message, true); }
  });

  $('btnSeed').addEventListener('click', async () => {
    if (!scope) return toast('请先选择话术分类', true);
    try {
      const r = await post('/seed/defaults' + roomQuery(scope));
      toast(r.created ? `已导入 ${r.created} 条默认话术` : '该范围已有话术，未重复导入');
      await loadScripts();
    } catch (e) { toast(e.message, true); }
  });

  function updateProductOptions() {
    $('scProductOptions').hidden = $('scTrigger').value !== 'keyword';
  }
  $('scTrigger').addEventListener('change', updateProductOptions);
  updateProductOptions();

  $('btnAddScript').addEventListener('click', async () => {
    const text = $('scText').value.trim();
    if (!text) return toast('请输入话术内容', true);
    const roomId = $('scRoom').value;
    if (!roomId) return toast('请选择新增话术所属分类', true);
    const kws = $('scKeywords').value.split(/[,，\s]+/).filter(Boolean);
    const product = $('scTrigger').value === 'keyword' ? $('scProduct').value.trim() : '';
    if (product) {
      if (!kws.length) return toast('请在关键词中填写至少一种问法', true);
      if (/[,，\s=]/.test(product) || kws.some(k => k.startsWith('商品='))) {
        return toast('商品名不能包含空格、逗号或等号，关键词只填问法', true);
      }
      kws.unshift('商品=' + product);
    }
    try {
      await post('/scripts', {
        room_id: roomNumber(roomId),
        role: $('scRole').value,
        trigger: $('scTrigger').value,
        keywords: kws,
        text,
        variables: [],
        priority: parseInt($('scPriority').value, 10) || 0,
        enabled: true,
      });
      $('scText').value = '';
      $('scKeywords').value = '';
      $('scProduct').value = '';
      await loadScripts();
      toast('已添加');
    } catch (e) { toast(e.message, true); }
  });

  $('scriptBody').addEventListener('click', async (e) => {
    const id = e.target.getAttribute('data-del');
    if (id) {
      try { await del('/scripts/' + id); await loadScripts(); toast('已删除'); } catch (err) { toast(err.message, true); }
    }
  });
  $('scriptBody').addEventListener('change', async (e) => {
    const pick = e.target.getAttribute('data-pick');
    if (pick) {
      const id = Number(pick);
      const i = state.picked.indexOf(id);
      if (e.target.checked && i < 0) state.picked.push(id);
      if (!e.target.checked && i >= 0) state.picked.splice(i, 1);
      disarmBulkDelete();
      syncBulkBar();
      return;
    }
    const id = e.target.getAttribute('data-toggle');
    if (id) {
      try {
        await patch('/scripts/' + id, { enabled: e.target.checked });
        await loadScripts();
      } catch (err) { toast(err.message, true); }
    }
  });

  // 全选只作用于「当前筛选看到的行」：跨筛选保留的那些不会被清掉，
  // 否则「换个筛选再全选」会把上一屏的勾选悄悄丢掉。
  $('pickAll').addEventListener('change', () => {
    const ids = state.scripts.map((s) => s.id);
    if ($('pickAll').checked) {
      const set = new Set(state.picked.concat(ids));
      state.picked = Array.from(set);
    } else {
      const drop = new Set(ids);
      state.picked = state.picked.filter((id) => !drop.has(id));
    }
    renderScripts();
  });

  $('btnBulkEnable').addEventListener('click', () => bulkScripts('enable'));
  $('btnBulkDisable').addEventListener('click', () => bulkScripts('disable'));
  $('btnBulkDelete').addEventListener('click', () => bulkScripts('delete'));
  $('btnBulkClear').addEventListener('click', () => { state.picked = []; renderScripts(); });
  $('bulkTrigger').addEventListener('change', (e) => {
    const v = e.target.value;
    e.target.value = '';
    if (v) bulkScripts('trigger', { trigger: v });
  });
  $('bulkRole').addEventListener('change', (e) => {
    const v = e.target.value;
    e.target.value = '';
    if (v) bulkScripts('role', { role: v });
  });
  $('bulkPriority').addEventListener('keydown', (e) => {
    if (e.key !== 'Enter') return;
    const v = Number(e.target.value);
    if (!Number.isFinite(v)) { toast('优先级要填数字', true); return; }
    e.target.value = '';
    bulkScripts('priority', { priority: v });
  });
  // 切换房间/筛选时旧选中跨库了，清掉更安全：另一个房间的 id 属于另一批话术

  // ---------------------------------------------------------------- 事件：直播间
  // 粘贴分享文案时只留链接：抖音的分享文案是「口令 + 中文 + 链接」混在一起的一长串，
  // 原样留在输入框里既看不清自己粘了什么，点「添加」时后端还要再花几百毫秒去抠链接，
  // 期间没有任何反馈，用户就以为页面卡死了。这里在粘贴的瞬间就把它洗成干净的一条链接。
  const SHARE_URL_RE = /https?:\/\/[^\s<>"'（）()【】]+/;
  function cleanRoomInput(raw) {
    const text = String(raw || '');
    const m = text.match(SHARE_URL_RE);
    if (m) return m[0].replace(/[.,;:!?，。；：！？]+$/, '');
    const digits = text.trim();
    if (/^\d{6,}$/.test(digits)) return digits;
    return text.trim();
  }
  $('roomUrl').addEventListener('paste', (e) => {
    const raw = (e.clipboardData || window.clipboardData);
    if (!raw) return;                       // 拿不到剪贴板就让浏览器自己粘
    const text = raw.getData('text') || '';
    const cleaned = cleanRoomInput(text);
    if (cleaned === text.trim()) return;    // 本来就是干净链接，不用接管
    e.preventDefault();
    $('roomUrl').value = cleaned;
    $('roomUrl').dispatchEvent(new Event('input', { bubbles: true }));
  });

  const deleteBox = $('deleteRoomBox');
  let roomToDelete = null, deletingRoom = false;
  $('cancelDeleteRoom').addEventListener('click', () => deleteBox.close());
  deleteBox.addEventListener('cancel', e => { if (deletingRoom) e.preventDefault(); });
  // close 事件可能晚于下一次 showModal，不能清空新打开的删除目标。
  deleteBox.addEventListener('close', () => { if (!deleteBox.open) roomToDelete = null; });
  $('confirmDeleteRoom').addEventListener('click', async () => {
    if (!deleteBox.open || deletingRoom || !roomToDelete) return;
    const room = roomToDelete;
    deletingRoom = $('confirmDeleteRoom').disabled = $('cancelDeleteRoom').disabled = true;
    $('confirmDeleteRoom').textContent = '正在删除…';
    try {
      const result = await del('/live/rooms/' + room.id);
      if (result?.ok !== true || result.id !== room.id) throw new Error('删除结果未确认，请刷新页面核对');
      state.rooms = state.rooms.filter(r => r.id !== room.id);
      deleteBox.close();
      renderRooms();
      $('roomUrl').focus({preventScroll:true});
      toast('已从 Liora 删除直播间 ' + roomLabel(room));
    } catch (err) {
      $('deleteRoomError').textContent = err.message;
      $('deleteRoomError').hidden = false;
      $('confirmDeleteRoom').hidden = true;
      $('cancelDeleteRoom').textContent = '返回列表';
    } finally {
      deletingRoom = $('confirmDeleteRoom').disabled = $('cancelDeleteRoom').disabled = false;
      $('confirmDeleteRoom').textContent = '确认删除';
      if (deleteBox.open) $('cancelDeleteRoom').focus();
    }
  });
  $('roomBody').addEventListener('click', e => {
    const remove = e.target.closest('[data-delete-room]');
    if (remove && !$('btnAddRoom').disabled) {
      if ($('roomBody').querySelector('form')) return toast('请先保存或取消正在编辑的备注');
      roomToDelete = state.rooms.find(r => r.id === Number(remove.dataset.deleteRoom));
      if (!roomToDelete) return;
      $('deleteRoomName').textContent = roomLabel(roomToDelete);
      $('deleteRoomError').hidden = true;
      $('confirmDeleteRoom').hidden = false;
      $('cancelDeleteRoom').textContent = '取消';
      deleteBox.showModal();
      $('cancelDeleteRoom').focus();
      return;
    }
    const button = e.target.closest('[data-edit-note]');
    if (!button || $('btnAddRoom').disabled) return;
    const room = state.rooms.find(r => r.id === Number(button.dataset.editNote));
    if (!room) return;
    const cell = button.closest('td');
    cell.innerHTML = `<form class="room-note">
      <input aria-label="房间 ${esc(room.room_id)} 的备注" maxlength="32" placeholder="输入备注，留空可清除">
      <button class="primary sm" type="submit">保存</button>
      <button class="text-btn" type="button">取消</button></form>`;
    const form = cell.querySelector('form'), input = form.querySelector('input');
    input.value = room.remark || '';
    input.focus();
    input.select();
    function close() {
      cell.innerHTML = roomNote(room);
      cell.querySelector('button').focus({preventScroll:true});
    }
    form.querySelector('[type=button]').addEventListener('click', close);
    input.addEventListener('keydown', e => { if (e.key === 'Escape' && !e.isComposing) close(); });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (input.disabled) return;
      const remark = input.value.trim();
      if (remark === (room.remark || '')) return close();
      for (const el of form.elements) el.disabled = true;
      try {
        const saved = await patch('/live/rooms/' + room.id + '/remark', {remark});
        room.remark = saved.remark;
        close();
        renderRoomChoices();
        toast(remark ? '备注已保存' : '备注已清除');
      } catch (err) {
        for (const el of form.elements) el.disabled = false;
        input.focus();
        toast(err.message, true);
      }
    });
  });

  $('btnAddRoom').addEventListener('click', async () => {
    if ($('roomBody').querySelector('form')) return toast('请先保存或取消正在编辑的备注');
    const v = cleanRoomInput($('roomUrl').value);
    const remark = $('roomRemark').value.trim();
    if (!v) return toast('请输入分享链接或直播间 ID', true);
    // 只处理自建服务接受的编号与明确分享地址。
    const btn = $('btnAddRoom');
    const label = btn.textContent;
    btn.disabled = $('roomUrl').disabled = $('roomRemark').disabled = true;
    btn.textContent = '解析中…';
    const slow = setTimeout(() => toast('正在解析直播间链接，请稍候…'), 1200);
    try {
      const saved = /^[A-Za-z0-9_.:-]{1,96}$/.test(v)
        ? await post('/live/rooms/manual?room_id=' + encodeURIComponent(v), remark ? {remark} : undefined)
        : await post('/live/rooms', { share_url: v, remark });
      $('roomUrl').value = '';
      $('roomRemark').value = '';
      await loadRooms();
      if (remark && saved.remark !== remark) return toast('这个直播间已有备注。要更改请点「修改备注」');
      if (returnToTaskAfterRoom && $('tab-rooms').classList.contains('active')) {
        navigate('live'); openTaskComposer();
        $('newTaskRoom').value = String(saved.id);
      } else toast('直播间已添加');
    } catch (e) { toast(e.message, true); }
    finally {
      clearTimeout(slow);
      btn.disabled = $('roomUrl').disabled = $('roomRemark').disabled = false;
      btn.textContent = label;
    }
  });

  // ---------------------------------------------------------------- 大模型配置
  // 凭据仅由部署者在服务端环境中配置。
  async function loadLlmSettings() {
    try {
      const d = await get('/llm/settings');
      $('llmProvider').value = d.provider || 'mock';
      $('llmModel').value = d.model || '';
      $('llmTimeout').value = d.timeout_seconds || '';
      $('llmBaseUrl').value = d.base_url || '';
      $('llmStatus').textContent = d.api_key_set ? '服务端已配置凭据（不提供查看）。' : '服务端未配置凭据；mock 模式不连接供应商。';
    } catch (e) { $('llmStatus').textContent = '加载失败：' + e.message; }
  }

  async function saveLlmSettings() {
    const msg = $('llmMsg');
    msg.style.color = '';
    msg.textContent = '保存中…';
    const body = {
      llm_provider: $('llmProvider').value,
      llm_base_url: $('llmBaseUrl').value.trim(),
      llm_model: $('llmModel').value.trim(),
      llm_timeout_seconds: $('llmTimeout').value.trim(),
    };
    try {
      const d = await post('/llm/settings', body);
      msg.style.color = '#35c26b';
      msg.textContent = '已保存并生效（' + d.provider + ' / ' + d.model + '）。可点「测试连通」确认。';
      await loadLlmSettings();
    } catch (e) {
      msg.style.color = '#ef4b5b';
      msg.textContent = '保存失败：' + e.message;
    }
  }

  async function testLlmSettings() {
    const msg = $('llmMsg');
    msg.style.color = '';
    msg.textContent = '正在用一句短问题测试上游…';
    try {
      if ($('llmProvider').value !== 'mock' && !window.confirm('用一条测试文本调用已配置的模型，可能按供应商费率计费。继续？')) {msg.textContent='已取消。';return;}
      const d = await post('/llm/settings/test', {});
      if (d.ok) {
        msg.style.color = '#35c26b';
        msg.textContent = '连通正常（provider=' + d.provider + '）。样例：' + (d.sample || '').slice(0, 40);
      } else {
        msg.style.color = '#ef4b5b';
        msg.textContent = '上游调用失败，已降级为模板句。请检查 key / 接口地址 / 模型名。';
      }
    } catch (e) {
      msg.style.color = '#ef4b5b';
      msg.textContent = '测试失败：' + e.message;
    }
  }

  // ---------------------------------------------------------------- 事件：设置
  $('btnApplyVoice').addEventListener('click', applyTtsVoice);
  $('btnTtsPreview').addEventListener('click', previewTts);
  document.querySelectorAll('#speedQuick .speed-btn').forEach((b) => {
    b.addEventListener('click', () => quickSetSpeed(b));
  });
  $('cloneList').addEventListener('change', updateCloneStatus);
  $('btnClone').addEventListener('click', createClone);
  $('btnCloneRefresh').addEventListener('click', refreshClone);
  $('btnCloneDelete').addEventListener('click', deleteClone);
  $('btnSinkApply').addEventListener('click', saveSink);
  $('btnSinkRescan').addEventListener('click', () => { loadSinks(); pcRoute.check(); });
  $('btnRouteAuto').addEventListener('click', () => pcRoute.configure());
  $('btnDeskRouteAuto').addEventListener('click', () => {
    pcRoute.configure(); navigate('settings', 'pcRouteHeading');
    $('pcRouteHeading').scrollIntoView({block:'center'});
  });
  $('btnRouteApp').addEventListener('click', () => pcRoute.app());
  $('btnRoutePicker').addEventListener('click', () => pcRoute.choose().catch(e => {
    $('pcRouteStatus').textContent = e.message + ' 也可在上方选择具体设备再点「应用」。';
  }));
  $('btnRoutePaired').addEventListener('click', () => pcRoute.confirm());
  $('btnRouteOff').addEventListener('click', () => {
    if (window.confirm('退出本页的分路保护并恢复原输出？不会更改直播伴侣的来源。')) pcRoute.disable();
  });
  window.addEventListener('storage', e => {
    if (e.key === 'liora_pc_route_v1' || (e.key === null && pcRoute.snapshot().mode !== 'off')) pcRoute.external();
  });
  navigator.permissions?.query({name:'speaker-selection'}).then(p => {
    p.addEventListener('change', () => { pcRoute.recheck(); });
  }).catch(() => {});
  // 插拔设备后 enumerateDevices 才会返回新的 deviceId，这里跟着系统事件刷新一次。
  if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
    navigator.mediaDevices.addEventListener('devicechange', () => { loadSinks(); pcRoute.recheck(); });
  }
  $('ttsVoice').addEventListener('change', () => {
    ++previewTicket;
    $('ttsPreviewAudio').pause();
    $('ttsPreviewAudio').removeAttribute('src');
    $('ttsPreviewAudio').style.display = 'none';
    const option = (state.tts?.voices || []).find((v) => v.id === $('ttsVoice').value);
    $('ttsPreviewMsg').textContent = option?.note === '克隆' ? '私人音色：可试听，直播请在任务里选用。' :
      '可先试听，不会保存；点「应用」才修改服务端默认音色。';
  });
  $('btnLlmSave').addEventListener('click', saveLlmSettings);
  $('btnLlmTest').addEventListener('click', testLlmSettings);
  $('btnPwd').addEventListener('click', async () => {
    $('pwdMsg').textContent = '';
    try {
      await post('/auth/change-password', { old_password: $('oldPwd').value, new_password: $('newPwd').value });
      $('pwdMsg').textContent = '密码已修改，请重新登录';
      $('pwdMsg').style.color = '#35c26b';
      setTimeout(() => $('btnLogout').click(), 1200);
    } catch (e) {
      $('pwdMsg').textContent = e.message;
      $('pwdMsg').style.color = '#ef4b5b';
    }
  });

  // 只有展开面板才读取，不发安装、登录、播报或其他写请求。
  let releaseLoad = 0;
  async function readReleaseNotes() {
    const seq = ++releaseLoad, status = $('releaseNotesStatus'), list = $('releaseNotesList');
    const retry = $('retryReleaseNotes');
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    list.replaceChildren(); status.textContent = '正在读取版本说明…';
    retry.disabled = true; retry.textContent = '刷新说明';
    try {
      const res = await fetch(API + '/client/latest', {signal: controller.signal, cache: 'no-store', credentials: 'omit'});
      if (!res.ok) throw Error();
      const found = await res.json();
      if (seq !== releaseLoad) return;
      if (!found || typeof found.available !== 'boolean') throw Error();
      if (!found.available || !(found.version_code > 0)) {
        status.textContent = '这台服务器尚未发布客户端版本。';
        return;
      }
      const older = (Array.isArray(found.history) ? found.history : [])
        .filter(x => x && Number.isSafeInteger(x.version_code) && x.version_code > 0 && x.version_code < found.version_code)
        .slice(0, 12);
      [found, ...older].forEach((row, i) => {
        const name = typeof row.version_name === 'string' && row.version_name.trim() || ('构建 ' + row.version_code);
        const block = document.createElement(i ? 'details' : 'section');
        const title = document.createElement(i ? 'summary' : 'h3');
        title.textContent = (i ? '历史版本 ' : '最新发布 ') + name + (row.published_on ? ' · ' + row.published_on : '');
        block.append(title);
        const lines = typeof row.notes === 'string' ? row.notes.slice(0,6000).split(/\r?\n/).map(s => s.trim()).filter(Boolean) : [];
        const items = document.createElement('ul');
        (lines.length ? lines : ['这次发布没有附上文字说明。']).forEach(line => {
          const item = document.createElement('li'); item.textContent = line; items.append(item);
        });
        block.append(items); list.append(block);
      });
      status.textContent = '';
    } catch (_) {
      if (seq === releaseLoad) {
        status.textContent = '读不到更新说明。请检查网络后重试。';
        retry.textContent = '重试';
      }
    } finally {
      clearTimeout(timeout);
      if (seq === releaseLoad) retry.disabled = false;
    }
  }
  $('releaseNotesPanel').addEventListener('toggle', () => {
    if ($('releaseNotesPanel').open) readReleaseNotes();
  });
  $('retryReleaseNotes').addEventListener('click', readReleaseNotes);
  $('openReleaseNotes').addEventListener('click', () => {
    $('releaseNotesPanel').open = true;
    navigate('settings', 'releaseNotesTitle');
  });

  // ---------------------------------------------------------------- Tab 切换
  function navigate(name, focusId) {
    const panel = $('tab-' + name);
    if (!panel) return;
    taskPreviewConsent = false; stopTaskPreview();
    returnToTaskAfterRoom = false;
    document.querySelectorAll('.tab').forEach(btn => {
      const here = btn.dataset.tab === name;
      btn.classList.toggle('active', here);
      if (here) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
    });
    document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p === panel));
    renderLiveLink();
    const target = (focusId && $(focusId)) || panel.querySelector('h1');
    if (target) target.focus({preventScroll:true});
    panel.scrollTop = 0; window.scrollTo(0,0);
    const safeLoad = fn => fn().catch(e => toast('读取失败：' + e.message, true));
    if (name === 'logs') [loadLogs, loadMetrics, loadClientErrors, loadUnanswered].forEach(safeLoad);
    if (name === 'live') safeLoad(loadAlerts);
    if (name === 'scripts') safeLoad(loadScripts);
  }
  function openForm(id) {
    const details = $(id);
    details.open = true;
    const field = details.querySelector('input:not([type=hidden]),select,textarea') || details.querySelector('summary');
    if (field) field.focus(); details.scrollIntoView({block:'nearest'});
  }
  document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => navigate(b.dataset.tab)));
  document.querySelectorAll('[data-desk-nav]').forEach(b => b.addEventListener('click', () => {
    if (b.dataset.deskNav === 'scripts' && state.currentTask && state.rooms.some(r => r.id === state.currentTask.room_id)) {
      chooseScope(String(state.currentTask.room_id));
    }
    navigate(b.dataset.deskNav, b.dataset.focus);
  }));
  document.querySelectorAll('[data-jump]').forEach(b => b.addEventListener('click', () => openForm(b.dataset.jump)));
  $('btnPrepare').addEventListener('click', () => navigate('rooms','roomUrl'));

  // ---------------------------------------------------------------- 定时刷新
  setInterval(() => { if (!$('app').hidden) refreshStats(); }, 3000);
  setInterval(() => { if (!$('app').hidden && $('tab-live').classList.contains('active')) loadAlerts(); }, 20000);
  setInterval(() => { if (!$('app').hidden && $('tab-logs').classList.contains('active')) loadLogs(); }, 5000);
  // 心跳：保活并让服务端及时清理僵尸订阅
  setInterval(() => {
    if (ws && ws.readyState === 1) { try { ws.send(JSON.stringify({ type: 'PING' })); } catch (e) {} }
  }, 20000);

  // ---------------------------------------------------------------- 自动登录
  if (token) {
    boot().catch(() => { $('login').hidden = false; $('app').hidden = true; });
  }
})();
