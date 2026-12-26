/* PC 控制台：只选择本页音频输出。没有直播伴侣控制通道。 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.LioraPcRoute = factory();
})(typeof globalThis === 'object' ? globalThis : this, function () {
  'use strict';
  const KEY = 'liora_pc_route_v1';
  const alias = id => !id || id === 'default' || id === 'communications';
  const caption = d => String(d.label || '').trim();
  const plain = s => String(s || '').replace(/^(default|communications|默认(?:设备)?|通信(?:设备)?)\s*[-–—:：]\s*/i, '').trim().toLowerCase();
  function systemDefault(d, outputs) {
    if (alias(d.deviceId)) return true;
    return outputs.some(a => (a.deviceId === 'default' || a.deviceId === '') &&
      ((d.groupId && d.groupId === a.groupId) || (caption(d) && plain(a.label) === plain(d.label))));
  }
  // 识别候选，而非检测实际的隔离或下游接收状态。不碰 ToDesk、普通扬声器或 CABLE Output 录音端。
  function isCandidate(d, out) {
    return !systemDefault(d, out) && /^cable(?:[- ][a-d])? input\s*\(vb-audio\b/i.test(caption(d));
  }
  const help = {
    off: '未启用自动配置，仍按原本的网页输出设置播放。',
    checking: '正在静默检查网页输出，不播放声音。',
    choose: '未找到唯一可用的专用输出。可按应用采集，或手动选择一个明确的非默认输出。',
    missing: '已记住的输出不在设备列表中。已拦住本页播报，不会切到扬声器；请重新连接或选择设备。',
    unsupported: '此页面不能指定输出。请用支持该功能的浏览器，通过 HTTPS 或 localhost 打开；也可按应用采集后人工核对。',
    denied: '没有输出设备权限。请在此站点重新授权选择输出；不会借用麦克风权限。',
    invalid: '这是系统默认设备，或不能确定所选输出。请选另一条明确的输出，不要将系统声音当成独立音轨。',
    error: '无法验证所选输出，本页不会改用默认设备。请重新检查或选择。',
    external: '另一个同站点窗口更改了分路。为免播错设备，本页已停止输出；请刷新以读取最新选择。',
    picker: '浏览器未提供输出选择窗口，请从可见的设备列表选取；不申请麦克风权限。',
    unpaired: '请先在直播伴侣核对 AI 与真人两路电平，并确认其他声音不混入。',
    changed: '输出配置有变动，本次操作已取消，请重试。'
  };
  function create(env) {
    let raw = null;
    try { raw = env.storage.getItem(KEY); } catch (_) {}
    let profile = {mode:'off', id:''};
    if (raw) {
      try {
        const p = JSON.parse(raw);
        if (!p || !['device','app'].includes(p.mode)) throw new Error();
        profile = {mode:p.mode, id:typeof p.id === 'string' ? p.id : '', paired:p.paired === true && p.mode === 'device'};
      } catch (_) { profile = {mode:'device', id:'', paired:false}; }
    }
    let held = false, rev = 0, seq = 0, available = [], good = false, label = '', issue = 'off', persisted = true;
    function snapshot() { return {mode:profile.mode, id:profile.id, paired:!!profile.paired, good, label, issue, persisted}; }
    function notify() { env.onChange?.(snapshot()); }
    function save() { try { if (profile.mode === 'off') env.storage.removeItem(KEY); else env.storage.setItem(KEY,JSON.stringify(profile)); persisted = true; } catch (_) { persisted = false; } }
    function stop() { ++rev; ++seq; good = false; label = ''; env.onStop?.(); }
    function markProblem(code) {
      ++rev; ++seq; good = false; issue = code;
      if (profile.paired) { profile.paired = false; save(); }
      env.onStop?.(); notify();
    }
    const errCode = e => e?.name === 'NotAllowedError' || e?.name === 'SecurityError' ? 'denied' : e?.name === 'NotFoundError' ? 'missing' : 'error';
    const error = code => Object.assign(new Error(help[code]),{code});
    function eligible(x) { return !alias(x.deviceId) && !systemDefault(x, available) && !!caption(x); }
    const sane = () => env.secure() && env.canBind() && !!env.media()?.enumerateDevices;
    async function list() {
      const ds = await env.media().enumerateDevices();
      return ds.filter(d => d.kind === 'audiooutput');
    }
    async function exact(el, id) {
      await el.setSinkId(id);
      if (el.sinkId !== id) throw error('error');
    }
    async function check(auto = false, manual = '') {
      if (held) return false;
      if (profile.mode === 'off') { issue = 'off'; notify(); return true; }
      if (profile.mode === 'app') { good = true; issue = 'application'; notify(); return true; }
      const version = rev, attempt = ++seq;
      issue = 'checking'; notify();
      const current = () => rev === version && seq === attempt;
      try {
        if (!sane()) throw error('unsupported');
        const out = await list();
        if (!current()) return false;
        available = out;
        let id = manual || profile.id;
        if (!id && auto) {
          const candidates = out.filter(d => isCandidate(d, out));
          if (candidates.length === 1) id = candidates[0].deviceId;
        }
        if (!id) throw error('choose');
        const chosen = out.find(d => d.deviceId === id);
        if (!chosen) throw error('missing');
        if (!eligible(chosen)) throw error('invalid');
        await exact(env.probe(), id);
        if (!current()) return false;
        if (profile.id !== id) { profile.paired = false; profile.id = id; save(); }
        label = caption(chosen); issue = 'bound'; good = true; notify(); return true;
      } catch (e) { if (current()) markProblem(e.code && help[e.code] ? e.code : errCode(e)); return false; }
    }
    async function configure(id = '') {
      if (held) return false;
      stop();
      if (profile.mode !== 'device') { profile = {mode:'device',id:'',paired:false}; save(); }
      if (id && id !== profile.id) { profile.id = id; profile.paired = false; save(); }
      return check(!profile.id, id);
    }
    async function choose() {
      if (held) throw error('external');
      // 必须在用户点击中调用 picker；不能先等待 enumerateDevices，失去瞬时授权。
      stop();
      if (profile.mode !== 'device') profile = {mode:'device',id:'',paired:false};
      profile.paired = false; save(); issue = 'checking'; notify();
      if (typeof env.media()?.selectAudioOutput !== 'function') { markProblem('picker'); throw error('picker'); }
      const old = rev;
      let d;
      try { d = await env.media().selectAudioOutput(profile.id ? {deviceId:profile.id} : {}); }
      catch (e) { if (rev !== old) throw error('changed'); const code = errCode(e); markProblem(code); throw error(code); }
      if (rev !== old) throw error('changed');
      if (!d?.deviceId || alias(d.deviceId)) { markProblem('invalid'); throw error('invalid'); }
      return configure(d.deviceId);
    }
    function app() {
      if (held) return;
      stop(); profile = {mode:'app', id:'', paired:false}; save();
      good = true; issue = 'application'; notify();
    }
    function external() {
      if (held) return;
      stop(); held = true; profile = {mode:'device',id:'',paired:false};
      issue = 'external'; notify(); // 只封住本标签，不能覆盖另一个窗口的新设置。
    }
    function disable() {
      held = false; stop(); profile = {mode:'off',id:'',paired:false}; available = []; issue = 'off'; save(); notify();
    }
    function recheck() {
      if (profile.mode === 'off') return Promise.resolve(true);
      stop();
      if (profile.mode === 'app') profile.paired = false; // 无法自动验证第三方进程来源
      return check();
    }
    async function confirm() {
      const v = rev;
      if (!await check() || rev !== v || profile.mode === 'off') return false;
      profile.paired = true; save(); notify(); return true;
    }
    async function preflight() {
      if (profile.mode === 'off') return;
      const v = rev;
      if (!await check()) throw error(issue in help ? issue : 'changed');
      if (rev !== v) throw error('changed');
      if (!profile.paired) throw error('unpaired');
    }
    async function bind(el, preview = false) {
      if (profile.mode === 'off') return;
      if (!good || (!preview && !profile.paired)) throw error(!good ? (help[issue] ? issue : 'error') : 'unpaired');
      const v = rev, id = profile.id;
      if (profile.mode === 'device') {
        try {
          if (!sane()) throw error('unsupported');
          await exact(el,id);
        } catch (e) {
          if (v !== rev) throw error('changed');
          const code = e.code && help[e.code] ? e.code : errCode(e);
          markProblem(code); throw error(code);
        }
      } else if (el.sinkId && typeof el.setSinkId === 'function') {
        // 重用试听元素时不可沿用上一种模式的专用输出。
        await exact(el,'');
      }
      if (v !== rev || !good || (!preview && !profile.paired)) throw error('changed');
    }
    function message() {
      if (profile.mode === 'off') return help.off;
      const scope = profile.paired ? '你已核对过直播伴侣；本页不能验证本场电平或观众声音。' : help.unpaired;
      const msg = issue === 'bound' ? '本页已绑定：' + label + '。' + scope :
        issue === 'application' ? '按应用采集：网页不能查看伴侣中的来源。' + scope : help[issue] || help.error;
      return persisted ? msg : msg + ' 浏览器未保存偏好，关闭后需重新设置。';
    }
    return {snapshot, message, configure, choose, app, disable, external, recheck, confirm, preflight, bind, check};
  }
  return {create, isCandidate, systemDefault};
});
