// 测试：到位检测 + 形态/序列持久化 + × 手动删除
const fs = require('fs');
const { JSDOM } = require('C:/Users/99131/.workbuddy/binaries/node/workspace/node_modules/jsdom');
const vm = require('vm');

const src = fs.readFileSync('go2_console.py', 'utf8');
const html = src.match(/HTML = r"""([\s\S]*?)"""/)[1];

// 模拟 localStorage（跨"重启"共享）
const store = {};
const ls = {
  getItem: k => (k in store ? store[k] : null),
  setItem: (k, v) => { store[k] = String(v); },
  removeItem: k => { delete store[k]; }
};

let calls = [];
let readPos = [0, 0, 0];  // 回读返回的物理坐标，测试里动态改
function makeDom(injectStore) {
  const dom = new JSDOM(html, { runScripts: 'outside-only', url: 'http://127.0.0.1:8080/' });
  const w = dom.window;
  // jsdom 的 window.localStorage 是只读 getter，用 defineProperty 覆盖成共享 mock
  if (injectStore) Object.defineProperty(w, 'localStorage', { value: ls, configurable: true });
  w.fetch = (url, opts) => {
    let body = {}; try { body = JSON.parse(opts.body || '{}'); } catch (e) {}
    calls.push({ url, body });
    let r = { ok: true, msg: 'ok' };
    if (url.indexOf('/api/arm/state') >= 0)
      r = { ok: true, controller: 'online', armed: true,
            pos: { x: readPos[0], y: readPos[1], z: readPos[2], grip: 1.28 } };
    if (url.indexOf('/api/arm/read') >= 0)
      r = { ok: true, msg: '回读: {"T":105}\n\r\n{"T":1051,"x":' + readPos[0] +
                          ',"y":' + readPos[1] + ',"z":' + readPos[2] + ',"t":3.2}' };
    return Promise.resolve({ json: () => Promise.resolve(r) });
  };
  w.navigator.sendBeacon = () => {};
  w.confirm = () => true;
  const ctx = dom.getInternalVMContext();
  ctx.fetch = w.fetch; ctx.navigator = w.navigator; ctx.Blob = w.Blob;
  if (injectStore) ctx.localStorage = ls;
  let script = html.match(/<script[^>]*>([\s\S]*?)<\/script>/)[1];
  const hook = `
    window.__T = {
      enable: function(){ armEnabled = true; },
      setPoses: function(p){ poses = p; renderPoses(); },
      setSeq: function(s){ SEQ.sel = s.map(String); SEQ.init = true; savePersist(); renderPoses(); },
      begin: function(){ beginSequence(); },
      stop: function(){ stopTransform(''); },
      parseReadPos: parseReadPos,
      state: function(){ return {nPoses:poses.length, seq:SEQ.sel.slice(), active:TF.active}; }
    };
  `;
  script = script.replace(/\}\)\(\);\s*$/, hook + '})();');
  vm.runInContext(script, ctx);
  return { dom, w, ctx };
}

const sleep = ms => new Promise(r => setTimeout(r, ms));
const traj = () => calls.filter(c => c.url.indexOf('/api/arm/trajectory') >= 0);
const endOf = c => { const p = c.body.points || []; return p[p.length - 1]; };
const fmt = p => p ? p.map(n => Number(n).toFixed(0)).join(',') : '--';

(async () => {
  // ===== TEST 1: 到位检测（未到位不进下一段）=====
  // 用共享 store，便于 TEST2 模拟"重启"读取持久化数据
  let { w, ctx } = makeDom(true);
  w.__T.enable();
  w.__T.setPoses([
    { id: 1, name: '形态一', tcp: [100, 0, 100], grip: 1.28 },
    { id: 2, name: '形态二', tcp: [200, 0, 100], grip: 2.48 },
    { id: 3, name: '形态三', tcp: [200, 100, 100], grip: 3.48 }
  ]);
  w.__T.setSeq(['1', '2', '3']);
  // parseReadPos 单测
  const parsed = w.__T.parseReadPos('回读: {"T":105}\n{"T":1051,"x":250.5,"y":-20,"z":-55,"t":3.2}');
  console.log('parseReadPos:', JSON.stringify(parsed));
  // 关闭循环、开启到位检测（默认开）、容差3、超时8
  w.document.getElementById('tfLoop').checked = false;
  w.document.getElementById('arrEnable').checked = true;
  w.document.getElementById('arrTol').value = '3';
  w.document.getElementById('arrTimeout').value = '8';
  readPos = [100, 0, 100];       // 起始位置，远离段1目标[200,0,100]
  calls = [];
  w.__T.begin();
  await sleep(2500);
  const beforeArrive = traj().length;
  console.log('TEST1a 未到位时 trajectory 次数:', beforeArrive, '(应=1，即只发了第1段)');
  readPos = [200, 0, 100];       // 机械臂到达段1目标
  await sleep(3000);
  const afterArrive = traj().length;
  console.log('TEST1b 到位后 trajectory 次数:', afterArrive, '(应=2，进入第2段)');
  const ok1 = beforeArrive === 1 && afterArrive >= 2;
  console.log('TEST1', ok1 ? 'PASS ✓ (未到位不进下一段，到位才进)' : 'FAIL ✗');
  w.__T.stop();

  // ===== TEST 2: 持久化（localStorage 保存 + 重载恢复）=====
  // 用共享 store 新建 DOM，应恢复刚才的 poses/seq
  calls = [];
  let { w: w2 } = makeDom(true);
  const st = w2.__T.state();
  console.log('\nTEST2 重载后状态:', JSON.stringify(st));
  const ok2 = st.nPoses === 3 && st.seq.length === 3;
  console.log('TEST2', ok2 ? 'PASS ✓ (形态+动作列表重启恢复)' : 'FAIL ✗');

  // ===== TEST3: × 手动删除单个动作 =====
  const sb = w2.document.getElementById('seqList');
  const delBtns = sb.querySelectorAll('.seq-del');
  console.log('\nTEST3 删除前动作行:', delBtns.length);
  delBtns[1].click();   // 删第2个动作
  const st2 = w2.__T.state();
  console.log('TEST3 删除后动作:', JSON.stringify(st2.seq));
  const ok3 = st2.seq.length === 2 && st2.seq.indexOf('2') < 0;
  console.log('TEST3', ok3 ? 'PASS ✓ (× 只移除被点动作，其余保留)' : 'FAIL ✗');

  console.log('\nFINAL:', (ok1 && ok2 && ok3) ? 'ALL PASS' : 'SOME FAIL');
  process.exit((ok1 && ok2 && ok3) ? 0 : 2);
})();
