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
    el.onclick = () => { try { const work=action(); notify(); if(work) work.then(notify).catch(e=>alert(e.message)); } catch (e) { alert(e.message); } };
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
  const capture = (automatic=false) => {
    if (!plan || plan.page !== location.href) throw Error('Start a new title first');
    const movie = plan.kind === 'movie';
    if (!automatic && movie && !confirm('Is the Subtitle quick filter enabled for this movie?')) return;
    const audio = automatic ? [] : ask('Active audio filter (use space for dual audio)', /^[a-z]{2}( [a-z]{2})*$/,plan.original).split(' ');
    if (!document.body.innerText.includes('Available Downloads')) throw Error('Open Available Downloads first');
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
      const tracks = automatic ? [plan.original, 'ta'].filter((code,i,list)=>
          list.indexOf(code)===i && tags.split(/[^A-Za-z]+/).includes(code.toUpperCase())) : audio;
      if (!tracks.length) continue;
      const unit = size[2].toUpperCase();
      const row = {name,quality:+q[1],audio:tracks,episode:ep?.[0]||'',subtitle_filter:movie,
        size:Math.round(+size[1]*(unit==='GB'?1e9:1e6)),display:size[1]+' '+unit,
        kbps:Number(tags.match(/(\d+)\s*kbps/i)?.[1]||0)};
      const existing = plan.rows.find(r=>r.name===name && r.size===row.size);
      if (existing) {
        existing.audio = [...new Set([...existing.audio,...tracks])];
      } else {
        plan.rows.push(row);
        count++;
      }
    }
    if (!automatic && !count) alert('No new matching rows. For season packs use /storeseries after receipt.');
    return count;
  };
  button('Capture', () => { capture(); });
  button('Scan qualities', async () => {
    if (!plan || plan.kind!=='movie' || plan.page!==location.href) throw Error('Start this movie first');
    if (!confirm('Enable Subtitle and clear audio filters first. Read original and Tamil tags from visible rows?')) return;
    const before = plan.rows.length;
    for (const quality of [720,1080,2160,480]) {
      if (location.href!==plan.page) throw Error('Page changed');
      const buttons=[...document.querySelectorAll('button,[role="button"]')].filter(el=>
        el.getClientRects().length && new RegExp('^'+quality+'p\\s*\\([0-9]+\\)$','i').test(el.innerText.trim()));
      if (buttons.length!==1) continue;
      buttons[0].click();
      await new Promise(done=>setTimeout(done,850));
      capture(true);
      notify();
    }
    if (before===plan.rows.length) alert('No new tagged rows found. Use Capture with one audio filter.');
  });
  button('Export', () => {
    if (!plan?.rows.length) throw Error('Capture rows first');
    const a=document.createElement('a');
    const {page,...output}=plan;
    if (/^\/content\//.test(location.pathname || '')) output.url=location.origin+location.pathname;
    a.href=URL.createObjectURL(new Blob([JSON.stringify(output)],{type:'application/json'}));
    a.download='catalogue.json';
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),3000);
  });
  panel.append(status);
})();
