import {bindContentDialog} from '../../shared/components/confirmDialog.mjs';
import {bindWorkbenchToggle} from '../../shared/components/workbenchToggles.mjs';
import {preference, reportDiagnostic} from '../../shared/api/diagnostics.mjs';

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

export function createAnnouncementDialog(dialog, renderMarkdown, startupSetting) {
  const modal = bindContentDialog(dialog);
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
    scrollCue.disconnect();
    reader.removeAttribute('data-more');
  });
  const skip = dialog.querySelector('[data-announcement-skip]');
  const save = bindWorkbenchToggle(startupSetting, 'showStartupAnnouncement');
  startupSetting.addEventListener('change', save);
  const skipKey = 'breeze.announcement.dismissed-content';
  const readSkip = () => preference(() => localStorage.getItem(skipKey), null);
  let digest;
  skip.addEventListener('change', () => {
    if (!digest) return;
    preference(() => {
      if (skip.checked) localStorage.setItem(skipKey, digest);
      else if (readSkip() === digest) localStorage.removeItem(skipKey);
    });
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

  function open(source, id) {
    digest = id;
    skip.disabled = !digest;
    skip.checked = Boolean(digest && readSkip() === digest);
    content = renderMarkdown(source ?? '');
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
    scrollCue.observe(readerEnd);
  }

  return {async open(source) {open(source,await contentDigest(source));}, async openAtStartup(readSource) {
    const key = 'breeze.announcement.startup-handled';
    if (!startupSetting.checked || preference(() => sessionStorage.getItem(key), null)) return;
    preference(() => sessionStorage.setItem(key,'1'));
    try {
      const source = await readSource();
      const id = await contentDigest(source);
      if (id && id !== readSkip() && startupSetting.checked && !dialog.ownerDocument.querySelector('dialog[open]')) open(source,id);
    } catch (error) {
      void reportDiagnostic('ui.asset_unavailable',error);
    }
  },
  };
}
