from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def test_create_response_diagnostic_is_scoped_and_preserves_native_requests() -> None:
    source = Path(__file__).resolve().parents[3] / "tools/hh_retrieval/browser_extension/phase15_native/application_state_bridge.js"
    script = source.read_text(encoding="utf-8")
    script = script[script.index("/* Observe only HH's own create response") :]
    node = shutil.which("node")
    assert node is not None
    harness = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const attributes = new Map();
class XHR {
  open(...args) { this.openArgs = args; return 'native-open'; }
  addEventListener(name, listener) { this.listener = listener; }
}
const secret = 'PRIVATE_TOKEN_DO_NOT_EXPORT';
const response = {status: 400, clone() {return {text: async () => JSON.stringify({errorCode:'POSITION_REQUIRED', token:secret, contact:secret})};}};
let fetchCalls = 0;
const context = {
  URL, XMLHttpRequest: XHR,
  location: {hostname:'hh.ru', pathname:'/profile/resume/professional_role', origin:'https://hh.ru', href:'https://hh.ru/profile/resume/professional_role'},
  document: {documentElement: {hasAttribute: key => attributes.has(key), setAttribute: (key, value) => attributes.set(key, value)}},
  window: {fetch: async (...args) => {fetchCalls++; return response;}},
};
vm.runInNewContext(SOURCE, context);
(async () => {
  const xhr = new XHR();
  assert.equal(xhr.open('POST', '/profile/shards/resume/create', true), 'native-open');
  assert.deepEqual(xhr.openArgs, ['POST', '/profile/shards/resume/create', true]);
  xhr.status=400; xhr.responseType=''; xhr.responseText=JSON.stringify({errorCode:'POSITION_REQUIRED', token:secret}); xhr.listener();
  const value=attributes.get('data-jsos-resume-create-network-diagnostic');
  assert(value.includes('status:400')); assert(value.includes('code:POSITION_REQUIRED')); assert(!value.includes(secret));
  attributes.clear();
  const returned = await context.window.fetch('https://hh.ru/profile/shards/resume/create', {method:'POST', body:'unchanged-private-body'});
  assert.equal(returned, response); assert.equal(fetchCalls, 1);
  await new Promise(resolve => setTimeout(resolve, 0));
  assert(!attributes.get('data-jsos-resume-create-network-diagnostic').includes(secret));
  attributes.clear();
  await context.window.fetch('https://hh.ru/profile/shards/resume/create', {method:'GET'});
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(attributes.size, 0);
  const other = new XHR(); other.open('POST', '/applicant/vacancy_response', true); assert.equal(other.listener, undefined);
})().catch(error => {console.error(error); process.exitCode=1;});
"""
    harness = harness.replace("SOURCE", repr(script))
    result = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
