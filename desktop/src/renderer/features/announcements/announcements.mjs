import {bindContentDialog} from '../../shared/components/confirmDialog.mjs';
import {saveWorkbenchToggle, workbenchToggle} from '../../shared/components/workbenchToggles.mjs';
import {preference, reportDiagnostic} from '../../shared/api/diagnostics.mjs';
import {createAnnouncementTicker} from './announcementTicker.mjs';

const tickerMarker = /^<!-- workbench-ticker -->[ \t]*\r?$/m;

function announcementTickerText(source, renderMarkdown) {
  if (typeof source !== 'string') return '';
  const marker = tickerMarker.exec(source);
  const nextLine = marker && source.slice(marker.index + marker[0].length).trimStart().split(/\r?\n/,1)[0];
  return nextLine && !nextLine.startsWith('#') ? renderMarkdown(nextLine).textContent : '';
}

function splitChapters(content) {
  const chapters = [];
  let elements = [];
  for (const element of content.children) {
    if (element.tagName === 'H2') {
      if (chapters.length) elements = [];
      chapters.push({title:element.textContent, elements});
    }
    elements.push(element);
  }
  return chapters;
}

export function createAnnouncementDialog(dialog, renderMarkdown) {
  const modal = bindContentDialog(dialog);
  const updateTicker = createAnnouncementTicker(dialog.querySelector('.announcement-ticker'));
  const sidebar = dialog.querySelector('.announcement-sidebar');
  const nav = dialog.querySelector('.announcement-nav');
  const picker = dialog.querySelector('.announcement-picker');
  const reader = dialog.querySelector('.announcement-reader');
  const readerEnd = dialog.ownerDocument.createElement('div');
  readerEnd.className = 'announcement-reader-end';
  readerEnd.setAttribute('aria-hidden','true');
  const scrollCue = new IntersectionObserver(([entry]) => {
    reader.toggleAttribute('data-more', Boolean(entry.rootBounds?.height && !entry.isIntersecting));
  }, {root:reader});
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    updateTicker('');
    scrollCue.disconnect();
    reader.removeAttribute('data-more');
  });
  const skip = dialog.querySelector('[data-announcement-skip]');
  const skipKey = 'breeze.announcement.dismissed-release';
  const legacyKey = 'breeze.announcement.dismissed-content';
  const migrationKey = 'breeze.announcement.startup-preference-migrated';
  const readSkip = () => preference(() => localStorage.getItem(skipKey), null);
  const startupMigrated = () => preference(() => localStorage.getItem(migrationKey) === '1', false);
  let release;
  skip.addEventListener('change', () => {
    if (!release) return;
    const saved = preference(() => {
      if (skip.checked) localStorage.setItem(skipKey, release);
      else if (readSkip() === release) localStorage.removeItem(skipKey);
      return true;
    }, false);
    if (!saved) skip.checked = readSkip() === release;
  });
  let chapters = [];
  let content;

  function showChapter(index) {
    const chapter = chapters[index];
    if (!chapter) return;
    content.replaceChildren(...chapter.elements);
    content.classList.toggle('announcement-long-term', chapter.title === '长期公告');
    for (const [chapterIndex, button] of Array.from(nav.children).entries()) {
      if (chapterIndex === index) button.setAttribute('aria-current', 'true');
      else button.removeAttribute('aria-current');
    }
    picker.value = String(index);
    reader.scrollTop = 0;
  }

  picker.addEventListener('change', () => showChapter(picker.selectedIndex));

  async function contentDigest(source) {
    if (!source?.trim()) return null;
    const bytes = new TextEncoder().encode(source.replaceAll('\r\n','\n'));
    const result = await crypto.subtle.digest('SHA-256',bytes);
    return Array.from(new Uint8Array(result), byte => byte.toString(16).padStart(2,'0')).join('');
  }

  async function releaseIdentity({markdown, version}) {
    if (!markdown?.trim()) return null;
    const id = typeof version === 'string' && version.trim() ? `version:${version.trim().replace(/^v/i, '')}`
      : `content:${await contentDigest(markdown)}`;
    const legacy = preference(() => localStorage.getItem(legacyKey), null);
    const startupDisabled = !workbenchToggle('showStartupAnnouncement') && !startupMigrated();
    if (!startupDisabled && !legacy) return id;
    const dismissed = startupDisabled || legacy === await contentDigest(markdown);
    const migrated = preference(() => {
      if (dismissed) localStorage.setItem(skipKey, id);
      localStorage.removeItem(legacyKey);
      if (startupDisabled) localStorage.setItem(migrationKey, '1');
      return true;
    }, false);
    if (startupDisabled && migrated) await saveWorkbenchToggle('showStartupAnnouncement', true);
    return id;
  }

  function open(source, id) {
    release = id;
    skip.disabled = !release;
    skip.checked = Boolean(release && readSkip() === release);
    content = renderMarkdown(source?.replace(tickerMarker,'') ?? '');
    chapters = splitChapters(content);
    sidebar.hidden = chapters.length === 0;
    nav.replaceChildren();
    picker.replaceChildren();
    if (!content.childElementCount) {
      const empty = document.createElement('p');
      empty.className = 'empty-state';
      empty.textContent = '暂无公告。';
      content.append(empty);
    }
    for (const [index, {title}] of chapters.entries()) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = title;
      button.setAttribute('aria-controls', reader.id);
      button.addEventListener('click', () => showChapter(index));
      nav.append(button);
      picker.add(new Option(title, String(index)));
    }
    reader.replaceChildren(content,readerEnd);
    if (chapters.length) showChapter(0);
    nav.scrollTop = 0;
    reader.scrollTop = 0;
    modal.open();
    updateTicker(announcementTickerText(source,renderMarkdown));
    scrollCue.observe(readerEnd);
  }

  return {async open(announcement) {open(announcement.markdown,await releaseIdentity(announcement));}, async openAtStartup(readSource) {
    const key = 'breeze.announcement.startup-handled';
    if (preference(() => sessionStorage.getItem(key), null)) return;
    preference(() => sessionStorage.setItem(key,'1'));
    try {
      const announcement = await readSource();
      const id = await releaseIdentity(announcement);
      if (id && id !== readSkip() && (workbenchToggle('showStartupAnnouncement') || startupMigrated()) &&
          !dialog.ownerDocument.querySelector('dialog[open]')) open(announcement.markdown,id);
    } catch (error) {
      void reportDiagnostic('ui.asset_unavailable',error);
    }
  },
  };
}
