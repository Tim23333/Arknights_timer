import test from 'node:test';
import assert from 'node:assert/strict';
import {bindPcConnectionDetails} from '../../src/renderer/shared/components/pcConnectionDetails.mjs';

function openDrawer(detect) {
  const rows = new Map();
  const attributes = new Map();
  rows.set('#pc-redetect', {
    setAttribute: (name, value) => attributes.set(name, value),
    removeAttribute: name => attributes.delete(name),
  });
  const root = {querySelector(selector) {
    if (!rows.has(selector)) rows.set(selector, {});
    return rows.get(selector);
  }};
  const drawer = bindPcConnectionDetails(root, detect);
  function publish(completedId) {
    drawer.update({online:true, engines:{source:'pc', general_enabled:true,
      pc_capture:{connection:{state:'connected', verified:true, completedId}},
      garrison_enabled:true, protocol_tool:'enhanced', protocol_status:'waiting_match'}});
  }
  publish(0);
  return {drawer, publish, attributes, button:rows.get('#pc-redetect'), label:rows.get('.pc-redetect-label'),
    banner:rows.get('#pc-status-stream')};
}

test('redetection waits for its result and coalesces repeated clicks', async () => {
  let respond, count = 0;
  const {drawer, publish, attributes, button, label, banner} = openDrawer(() => {
    count++;
    return new Promise(resolve => { respond = resolve; });
  });
  try {
    const request = button.onclick();
    assert.equal(button.disabled, true);
    assert.equal(attributes.get('aria-busy'), 'true');
    assert.equal(label.textContent, '检测中…');
    await button.onclick();
    assert.equal(count, 1);
    respond({accepted:true, requestId:2});
    await request;
    publish(1);
    assert.equal(button.disabled, true);
    publish(2);
    assert.equal(button.disabled, false);
    assert.equal(attributes.has('aria-busy'), false);
    assert.equal(label.textContent, '重新检测');
    assert.equal(banner.textContent, '已重新检测客户端');
  } finally { drawer.close(); }
});

test('disconnection discards an outstanding response and hides stale state', async () => {
  let respond;
  const {drawer, button, banner} = openDrawer(() => new Promise(resolve => { respond = resolve; }));
  try {
    const request = button.onclick();
    drawer.update({online:false});
    respond({accepted:true, requestId:3});
    await request;
    assert.equal(button.disabled, true);
    assert.equal(banner.textContent, '正在等待工具包状态连接恢复…');
  } finally { drawer.close(); }
});
