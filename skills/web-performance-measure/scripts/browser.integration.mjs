import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { launch } from 'chrome-launcher';
import { defaultSettings } from 'lighthouse/core/config/constants.js';
import { openObservedPage } from './measure.mjs';

// 需要本机 Chrome，单独执行以免干扰正式性能采样。
test('稳定期首次导航使用移动 UA、viewport 与 Client Hints', async () => {
  const requests = [];
  const server = createServer((req, res) => {
    requests.push(req.headers);
    res.setHeader('Content-Type', 'text/html');
    res.end('<meta name="viewport" content="width=device-width"><main>ready</main>');
  }).listen(0, '127.0.0.1');
  await once(server, 'listening');
  let chrome;
  let page;
  try {
    chrome = await launch({chromeFlags: ['--headless=new', '--no-first-run'], logLevel: 'silent'});
    page = await openObservedPage(chrome.port, `http://127.0.0.1:${server.address().port}`, 'main', 3000, defaultSettings);
    const { result } = await page.call('Runtime.evaluate', {expression: '({width:innerWidth, mobile:navigator.userAgentData.mobile, touch:navigator.maxTouchPoints})', returnByValue: true});
    assert.equal(result.value.width, defaultSettings.screenEmulation.width);
    assert.equal(result.value.mobile, true);
    assert.ok(result.value.touch > 0);
    assert.match(requests[0]['user-agent'], /Mobile/);
    assert.equal(requests[0]['sec-ch-ua-mobile'], '?1');
  } finally {
    page?.close();
    await chrome?.kill();
    await new Promise(resolve => server.close(resolve));
  }
});
