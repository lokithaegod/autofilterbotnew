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
