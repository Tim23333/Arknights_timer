import {bindContentDialog} from '../../shared/components/confirmDialog.mjs';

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
  const sidebar = dialog.querySelector('.announcement-sidebar');
  const nav = dialog.querySelector('.announcement-nav');
  const picker = dialog.querySelector('.announcement-picker');
  const reader = dialog.querySelector('.announcement-reader');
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

  return {
    open(source) {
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
      reader.replaceChildren(content);
      if (chapters.length) showChapter(0);
      nav.scrollTop = 0;
      reader.scrollTop = 0;
      modal.open();
    },
  };
}
