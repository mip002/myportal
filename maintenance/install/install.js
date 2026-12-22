'use strict';
const switches = document.querySelectorAll('[data-choice]');
const address = document.getElementById('address');
const load = document.getElementById('load');
const startup = document.getElementById('startup');
const edge = {load:load.textContent,startup:startup.textContent};
function show(browser) {
  for (const btn of switches) btn.setAttribute('aria-pressed', String(btn.dataset.choice === browser));
  address.textContent = browser + '://extensions';
  load.textContent = browser === 'edge' ? edge.load : '开启「开发者模式」，点击「加载已解压的扩展程序」，选择第一步的文件夹。';
  startup.textContent = browser === 'edge' ? edge.startup : '在 Chrome 设置的「启动时」中选择打开新标签页。需要主页按钮时，在「外观」中启用它并选择新标签页。';
}
for (const btn of switches) btn.onclick = () => show(btn.dataset.choice);
if (/Chrome\//.test(navigator.userAgent) && !/Edg\//.test(navigator.userAgent)) show('chrome');
for (const btn of document.querySelectorAll('[data-copy]')) {
  const label=btn.querySelector('span'), original=label.textContent;
  let timeout;
  btn.onclick=async()=>{
    const text = btn.dataset.copy === 'page' ? location.origin+'/extension/' : address.textContent;
    const fallback=document.getElementById('fallback');
    try {
      await navigator.clipboard.writeText(text);
      fallback.hidden=true;
      label.textContent='已复制';
    } catch {
      fallback.textContent='请手动复制 '+text;
      fallback.hidden=false;
    }
    clearTimeout(timeout);
    timeout=setTimeout(()=>{label.textContent=original;fallback.hidden=true},4000);
  };
}
