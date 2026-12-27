// ==UserScript==
// @name CineBuddy catalogue selection
// @match https://phonofilm.cc/*
// @grant none
// ==/UserScript==
(() => {
  'use strict';
  const panel = document.createElement('div');
  panel.style.cssText = 'position:fixed;top:4px;left:4px;z-index:2147483647;background:#222;color:white;padding:6px;font:14px sans-serif';
  document.body.append(panel);
  let plan;
  const status = document.createElement('span');
  const notify = () => status.textContent = plan ? ' ' + plan.title + ' · ' + plan.rows.length : '';
  const button = (name, action) => {
    const el = document.createElement('button');
    el.textContent = name;
    el.style.cssText = 'background:#184d43;color:white;padding:6px;margin:2px';
    el.onclick = () => { try { action(); notify(); } catch (e) { alert(e.message); } };
    panel.append(el);
  };
  const ask = (question, pattern, initial='') => {
    const value = (prompt(question, initial) || '').trim();
    if (!pattern.test(value)) throw Error('Cancelled or invalid input');
    return value;
  };
  button('New title', () => {
    const title = ask('Title and year', /.+/);
    const original = ask('Original audio code (en, ko, ta, etc.)', /^[a-z]{2}$/);
    const kind = ask('movie, series or drama', /^(movie|series|drama)$/, 'movie');
    plan = {title, original, kind, rows:[], page:location.href};
  });
  button('Capture', () => {
    if (!plan || plan.page !== location.href) throw Error('Start a new title first');
    const movie = plan.kind === 'movie';
    if (movie && !confirm('Is the Subtitle quick filter enabled for this movie?')) return;
    const audio = ask('Active audio filter (use space for dual audio)', /^[a-z]{2}( [a-z]{2})*$/,plan.original).split(' ');
    const text = document.body.innerText.split('Available Downloads').pop().split('Download subtitles')[0];
    const lines = text.split(/\n/).map(s=>s.trim());
    const video = /\.(mkv|mp4|webm|avi|m4v|mov)$/i;
    let count = 0;
    for (let i=0;i<lines.length;i++) {
      const name = lines[i];
      if (!video.test(name)) continue;
      let end = i+1;
      while (end<lines.length && !video.test(lines[end]) && end<i+18) end++;
      const tags = lines.slice(i+1,end).join(' ');
      if (movie && !/\bSUB\b/i.test(tags)) continue;
      const size = tags.match(/\b(\d+(?:\.\d+)?)\s*(MB|GB)\b/i);
      const q = (tags+' '+name).match(/\b(480|720|1080|2160)p\b/i);
      const ep = name.match(/S\d{1,3}E\d{1,4}/i);
      if (!size || !q || (!movie && !ep)) continue;
      const unit = size[2].toUpperCase();
      const row = {name,quality:+q[1],audio,episode:ep?.[0]||'',subtitle_filter:movie,
        size:Math.round(+size[1]*(unit==='GB'?1e9:1e6)),display:size[1]+' '+unit,
        kbps:Number(tags.match(/(\d+)\s*kbps/i)?.[1]||0)};
      if (!plan.rows.some(r=>r.name===name && r.size===row.size)) {
        plan.rows.push(row);
        count++;
      }
    }
    if (!count) alert('No new matching rows. For season packs use /storeseries after receipt.');
  });
  button('Export', () => {
    if (!plan?.rows.length) throw Error('Capture rows first');
    const a=document.createElement('a');
    const {page,...output}=plan;
    a.href=URL.createObjectURL(new Blob([JSON.stringify(output)],{type:'application/json'}));
    a.download='catalogue.json';
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),3000);
  });
  panel.append(status);
})();
