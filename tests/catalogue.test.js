// Offline smoke test of the userscript against rendered catalogue text.
const assert = require('node:assert/strict');
const buttons = {};
const answers = ['Example 1990','en','movie','en'];
global.prompt = () => answers.shift();
global.confirm = () => true;
global.alert = assert.fail;
let download;
global.document = {
  body: {innerText:'Available Downloads\nMovie.720p.mkv\n720p\n900.21 MB\nSUB\nEN\n1199 kbps\nOther.mkv\n720p\n800 MB\nDownload subtitles',append(){}},
  createElement:()=>({style:{}, append(el){buttons[el.textContent]=el;},click(){download=this.href;}})
};
global.location = {href:'https://phonofilm.cc/'};
require('../tools/catalogue.user.js');
for(const name of ['New title','Capture','Export']) buttons[name].onclick();
require('node:buffer').resolveObjectURL(download).text().then(text=>{
  const result=JSON.parse(text);
  assert.equal(result.rows.length,1);
  assert.equal(result.rows[0].size,900210000);
  assert.equal(result.rows[0].kbps,1199);
  assert.equal(result.rows[0].subtitle_filter,true);
});
const controls = [720,1080,2160,480].map(q=>({
  getClientRects:()=>[{}],innerText:q+'p (3)',
  click(){
    document.body.innerText = 'Available Downloads\n'+['EN','TA','HI'].map(lang=>
      'Example.'+lang+'.'+q+'p.mkv\n'+q+'p\n980 MB\nSUB\n'+lang).join('\n')+'\nDownload subtitles';
  }
}));
document.querySelectorAll = ()=>controls;
answers.push('Example 1991','en','movie');
buttons['New title'].onclick();
global.setTimeout = (cb,ms)=>{if(ms<3000) queueMicrotask(cb);};
buttons['Scan qualities'].onclick();
setImmediate(async()=>{
  buttons.Export.onclick();
  const obj=JSON.parse(await require('node:buffer').resolveObjectURL(download).text());
  assert.equal(obj.rows.length,8);
  assert.deepEqual(obj.rows.map(r=>r.audio[0]),['en','ta','en','ta','en','ta','en','ta']);
});
