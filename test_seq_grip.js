// 真实 DOM 交互测试：多形态序列 + 0键夹爪toggle打断
const fs = require('fs');
const { JSDOM } = require('C:/Users/99131/.workbuddy/binaries/node/workspace/node_modules/jsdom');
const vm = require('vm');

const src = fs.readFileSync('go2_console.py', 'utf8');
const hm = src.match(/HTML = r"""([\s\S]*?)"""/);
if (!hm) { console.error('HTML template not found'); process.exit(1); }
const html = hm[1];

const calls = [];
const dom = new JSDOM(html, { runScripts: 'outside-only', url: 'http://127.0.0.1:8080/' });
const w = dom.window;
w.fetch = (url, opts) => {
  let body = {}; try { body = JSON.parse(opts.body || '{}'); } catch (e) {}
  calls.push({ url, body });
  let r = { ok: true, msg: 'ok' };
  if (url.indexOf('/api/arm/state') >= 0)
    r = { ok: true, controller: 'online', pyserial: true, armed: true,
          pos: { x: 100, y: 0, z: 100, grip: 1.28 } };
  return Promise.resolve({ json: () => Promise.resolve(r) });
};
w.navigator.sendBeacon = () => {};
const ctx = dom.getInternalVMContext();
ctx.fetch = w.fetch; ctx.navigator = w.navigator; ctx.Blob = w.Blob;
const sm = html.match(/<script[^>]*>([\s\S]*?)<\/script>/);
let script = sm[1];
// 生产脚本是 IIFE，测试时临时注入钩子到闭包末尾（不修改 go2_console.py 源码）
const hook = `
  window.__T = {
    setPoses: function(p){ poses = p; renderPoses(); },
    setSeq: function(s){ SEQ.sel = s; SEQ.init = true; renderPoses(); },
    enable: function(){ armEnabled = true; },
    begin: function(){ beginSequence(); },
    stop: function(){ stopTransform(''); },
    getBusy: function(){ return armBusy; },
    state: function(){ return {armEnabled:armEnabled, TFactive:TF.active, estop:estop, gripToggleNext:gripToggleNext}; }
  };
`;
script = script.replace(/\}\)\(\);\s*$/, hook + '})();');
vm.runInContext(script, ctx);

const trajCalls = () => calls.filter(c => c.url.indexOf('/api/arm/trajectory') >= 0);
const gripCalls = () => calls.filter(c => c.url.indexOf('/api/arm/grip') >= 0);
const endOf = c => { const p = c.body.points || []; return p[p.length - 1]; };
const fmt = p => p ? p.map(n => Number(n).toFixed(0)).join(',') : '--';

// ===== TEST 1: 多形态动作序列（3 形态 + 循环）=====
w.__T.enable();
w.__T.setPoses([
  { id: 1, name: '形态一', tcp: [100, 0, 100], grip: 1.28 },
  { id: 2, name: '形态二', tcp: [200, 0, 100], grip: 2.48 },
  { id: 3, name: '形态三', tcp: [200, 100, 100], grip: 3.48 }
]);
w.__T.setSeq(['1', '2', '3']);
console.log('序列提示:', w.document.getElementById('seqHint').textContent);
w.__T.begin();

setTimeout(() => {
  const tc = trajCalls();
  console.log('\nTEST1 trajectory 下发次数:', tc.length, '(3段循环，2s 内应 >=4)');
  tc.slice(0, 5).forEach((c, i) => {
    const pts = c.body.points || [];
    console.log('  段' + (i + 1) + ' N=' + pts.length + ' interval=' + c.body.interval +
                ' 终点=[' + fmt(endOf(c)) + ']');
  });
  // 期望段1终点=形态二[200,0,100]，段2=形态三[200,100,100]，段3=形态一[100,0,100]，段4=形态二
  const e = i => { const p = endOf(tc[i]); return p ? p.map(n => Number(n).toFixed(0)).join(',') : ''; };
  const ok1 = tc.length >= 4 && e(0) === '200,0,100' && e(1) === '200,100,100' &&
              e(2) === '100,0,100' && e(3) === '200,0,100';
  console.log('TEST1', ok1 ? 'PASS ✓ (1→2→3→1→2 循环)' : 'FAIL ✗');

  // ===== TEST 2: 0 键 toggle，运动中反向打断 =====
  w.__T.stop();   // 先停掉序列，否则 TF.active 会正确拦住手动夹爪键
  console.log('TEST2 按键前状态:', JSON.stringify(w.__T.state()));
  const before = gripCalls().length;
  const key0 = () => w.document.dispatchEvent(new w.KeyboardEvent('keydown', { key: '0', bubbles: true }));
  key0(); key0(); key0();
  console.log('TEST2 按键后状态:', JSON.stringify(w.__T.state()));
  const gc = gripCalls().slice(before);
  console.log('\nTEST2 0键连按3次 grip 动作:', gc.map(c => c.body.action).join(' → '));
  console.log('TEST2 armBusy =', w.__T.getBusy(), '(应 false：绕过忙锁，反向不被吞)');
  const ok2 = gc.length === 3 && gc[0].body.action === 'open_full' &&
              gc[1].body.action === 'close_full' && gc[2].body.action === 'open_full' &&
              w.__T.getBusy() === false;
  console.log('TEST2', ok2 ? 'PASS ✓ (全开→全闭→全开，可打断)' : 'FAIL ✗');

  console.log('\nFINAL:', (ok1 && ok2) ? 'ALL PASS' : 'SOME FAIL');
  process.exit((ok1 && ok2) ? 0 : 2);
}, 2200);
