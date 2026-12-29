"""Create an offline copy that exercises the actual guide controls in a browser."""

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE = """
<script>
(async () => {
  const report = document.createElement('p');
  report.setAttribute('role', 'status');
  report.style.cssText = 'background:#842b1d;color:white;padding:12px';
  const failure = 'FAIL — проверка поиска не завершилась';
  report.textContent = failure;
  document.body.prepend(report);

  function check(condition, message) {
    if (!condition) throw new Error(message);
  }

  try {
    const picker = document.getElementById('language-picker');
    function toggleLanguage(target, expected) {
      target.click();
      check(document.documentElement.lang === expected, 'Expected language ' + expected);
    }

    const repositoryLink = document.querySelector('.views a[href="https://github.com/timmyb32r/timmyb32r-coding-skill"]');
    function checkRepositoryLink() {
      check(repositoryLink && repositoryLink.offsetHeight, 'GitHub link visible');
      check(repositoryLink.getBoundingClientRect().right <= picker.getBoundingClientRect().left,
            'GitHub link does not overlap language picker');
      check(picker.getBoundingClientRect().right <= document.documentElement.clientWidth,
            'Toolbar fits viewport');
      check(!repositoryLink.hasAttribute('aria-current'), 'GitHub is an external link');
    }
    checkRepositoryLink();
    check(document.documentElement.lang === 'en', 'English is the default');
    check(document.querySelector('h1').textContent === 'How I write code', 'English title');
    const englishQuery = document.getElementById('query');
    englishQuery.value = 'D11.2';
    englishQuery.dispatchEvent(new Event('input'));
    check(document.querySelectorAll('article:not([hidden])').length === 1,
          'English search');
    check(!document.getElementById('d11.2').hidden, 'English deep link');
    const panels = document.querySelectorAll('article > details.cases');
    check(panels.length === document.querySelectorAll('article').length, 'Every rule has a case list');
    const panel = document.querySelector('#d11 > .cases');
    const sample = panel.querySelector('.case[data-suite="repair"]');
    const answer = sample.querySelector('.answer');
    for (const item of [panel, sample, answer]) {
      check(!item.open, 'Case details should initially be closed');
      item.querySelector('summary').click();
    }
    const practice = panel.querySelector('.case[data-suite="history"]');
    practice.open = true;
    practice.querySelector('.answer').open = true;
    const prompt = practice.querySelector('.prompt');
    const criterion = practice.querySelector('.answer p');
    const englishPrompt = prompt.innerText;
    const englishCriterion = criterion.innerText;
    const practiceCode = practice.querySelector('pre').innerText;
    check(englishPrompt.includes('taxes') && englishCriterion.includes('invoice'), 'English case');
    const original = sample.querySelector('pre').textContent;
    toggleLanguage(picker.querySelector('[lang="en"]'), 'ru');
    check(practice.open && practice.querySelector('.answer').open, 'раскрытое задание');
    check(prompt.innerText.includes('налог') && !prompt.innerText.includes('taxes'), 'условие по-русски');
    check(criterion.innerText.includes('сумму') && !criterion.innerText.includes('invoice'), 'критерий по-русски');
    check(practice.querySelector('pre').innerText === practiceCode, 'код задания не изменился');
    check(sample.open && answer.open, 'ответ при смене языка');
    check(sample.querySelector('pre').textContent === original, 'исходный код при смене языка');
    check(document.querySelector('h1').textContent === 'Как я пишу код', 'Russian title');
    const input = document.getElementById('query');
    const filter = document.getElementById('source');
    const values = document.getElementById('values');
    check(values && values.querySelector('ul > li') && values.offsetHeight > 0, 'список ценностей');
    const all = Array.from(document.querySelectorAll('article'));
    const visible = () => all.filter(article => !article.hidden);
    function search(term, id, parts = []) {
      input.value = term;
      input.dispatchEvent(new Event('input'));
      const matches = visible();
      check(matches.length === 1 && matches[0].id === id, term);
      const shown = matches[0].querySelectorAll('.part:not([hidden])');
      check(Array.from(shown, part => part.id).join() === parts.join(), term + ' — подпункты');
    }

    check(filter.options.length === 4, 'источники комментариев');
    for (const option of filter.options) {
      filter.value = option.value;
      filter.dispatchEvent(new Event('change'));
      check(values.hidden === Boolean(option.value), 'ценности при фильтрации');
      const expected = all.filter(article => Array.from(
        article.querySelectorAll('.comment:not(.intro)>strong'),
        label => !option.value || label.textContent === option.value
      ).some(Boolean));
      check(visible().length === expected.length && expected.every(article => !article.hidden),
            option.textContent);
    }

    filter.value = 'От автора';
    filter.dispatchEvent(new Event('change'));
    search('великое благо', 'n09');
    filter.value = 'Пояснение редактора';
    filter.dispatchEvent(new Event('change'));
    check(!visible().length && !document.getElementById('empty').hidden, 'пустой результат');
    filter.value = '';
    filter.dispatchEvent(new Event('change'));
    for (const term of ['p99', 'P99']) search(term, 'd25');
    search('D11.1', 'd11', ['d11.1']);
    search('D11.2', 'd11', ['d11.2']);
    search('G31', 'g31');
    check(document.querySelector('#g31 .comment p strong'), 'жирный текст в G31');
    const code = document.querySelector('#g31 .comment pre code');
    check(code && code.textContent.includes('expectedOutput'), 'код в G31');
    check(getComputedStyle(code.parentElement).whiteSpace === 'pre', 'отступы в G31');
    search('N01', 'n01');
    check(document.querySelector('#n01 .comment h5'), 'заголовок в N01');
    check(document.querySelector('#n01 .comment li code'), 'список в N01');
    check(document.querySelector('#n01 .comment em'), 'курсив в N01');
    search('OUSTERHOUT02', 'ousterhout02');
    search('I04.2', 'i04', ['i04.2']);
    search('I04', 'i04', ['i04.1', 'i04.2']);
    search('D11', 'd11', ['d11.1', 'd11.2']);
    check(values.hidden, 'результаты поиска сразу под заголовком');
    input.value = '';
    input.dispatchEvent(new Event('input'));
    check(visible().length === all.length, 'сброс');
    check(values.offsetHeight > 0, 'возврат списка ценностей после сброса');
    search('I04.2', 'i04', ['i04.2']);
    toggleLanguage(picker.querySelector('[lang="ru"]'), 'en');
    check(prompt.innerText === englishPrompt && criterion.innerText === englishCriterion,
          'Original English case restored');
    for (const fraction of [0, 0.5, 1]) {
      for (const language of ['ru', 'en']) {
        const bounds = picker.getBoundingClientRect();
        const x = bounds.left + 2 + fraction * (bounds.width - 4);
        const target = document.elementFromPoint(x, bounds.top + bounds.height / 2);
        check(picker.contains(target), 'The entire language switch must be clickable');
        target.dispatchEvent(new MouseEvent('click', {bubbles: true}));
        check(document.documentElement.lang === language, 'Repeated click at ' + x);
      }
    }
    check(document.getElementById('d11.2'), 'anchors survive language switching');
    check(document.getElementById('source').options.length === 4,
          'source options are not duplicated');
    check(!document.getElementById('d11.2').hidden, 'search state survives switch');
    async function navigate(hash) {
      const changed = new Promise(resolve => window.addEventListener('hashchange', resolve, {once:true}));
      document.querySelector('.views a[href="' + hash + '"]').click();
      await changed;
    }
    await navigate('#leaderboard');
    checkRepositoryLink();
    const board = document.getElementById('leaderboard');
    check(board.offsetHeight && !englishQuery.offsetHeight, 'Leaderboard page');
    check(!board.querySelector('#scores-all [data-skill="fx"]'), 'Specialist excluded from overall');
    const buttons = board.querySelectorAll(':scope > .disciplines button');
    const transferia = document.getElementById('benchmark-transferia');
    const scb = document.getElementById('benchmark-scb');
    const history = document.getElementById('benchmark-exercism');
    check(transferia.offsetHeight && !scb.offsetHeight && !history.offsetHeight, 'Transferia first');
    check(buttons[0].getAttribute('aria-pressed') === 'true', 'Transferia selection');
    const entrant = transferia.querySelector('[data-transferia]');
    if (entrant) {
      entrant.querySelector('summary').click();
      check(entrant.innerText.includes('Stages by status'), 'Transferia stage totals');
      toggleLanguage(picker, 'ru');
      check(entrant.open && entrant.innerText.includes('Этапы по статусам'), 'Transferia in Russian');
      toggleLanguage(picker, 'en');
      entrant.querySelector('summary').click();
    } else {
      check(transferia.innerText.includes('No results published yet.'), 'Missing Transferia data');
    }
    check(document.documentElement.scrollWidth <= document.documentElement.clientWidth, 'Leaderboard width');
    buttons[0].focus();
    function choose(key, index, panel) {
      document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key, cancelable:true}));
      check(document.activeElement === buttons[index] && panel.offsetHeight, key + ' switches benchmark');
      check(Array.from(buttons).filter(button => button.tabIndex === 0).length === 1, 'One tab stop');
    }
    choose('End', 2, history);
    check(history.innerText.includes('91.88'), 'Try 05 remains available');
    choose('Home', 0, transferia);
    choose('ArrowRight', 1, scb);
    check(document.documentElement.scrollWidth <= document.documentElement.clientWidth, 'SlopCodeBench width');
    const profiles = scb.querySelectorAll(':scope > .standings > details[data-profile]');
    check(profiles.length === 6, 'Six profiles');
    check(profiles[0].dataset.profile === 'ousterhout' && profiles[0].innerText.includes('91.67'), 'Try 09 leader');
    const timmy = profiles[2];
    check(timmy.dataset.profile === 'timmy' && timmy.innerText.includes('90.62'), 'Try 09 third place');
    timmy.querySelector('summary').click();
    check(timmy.innerText.includes('6/8') && timmy.innerText.includes('374/376'), 'Try 09 scores');
    check(timmy.open && timmy.querySelector('.breakdown').offsetHeight, 'Try 09 details');
    toggleLanguage(picker, 'ru');
    checkRepositoryLink();
    check(timmy.open && timmy.innerText.includes('90,62'), 'Рейтинг Try 09 на русском');
    toggleLanguage(picker, 'en');
    timmy.querySelector('summary').click();
    const previous = board.querySelector('details[data-trial="08"]');
    previous.querySelector('summary').click();
    check(previous.open && previous.innerText.includes('81.60'), 'Try 08 remains available');
    previous.querySelector('summary').click();
    const fx = board.querySelector('button[aria-controls="scores-C"]');
    const archive = fx.closest('details');
    archive.querySelector('summary').click();
    check(archive.open && fx.offsetHeight, 'Fx button visible before clicking');
    const before = fx.getBoundingClientRect();
    const firstFrame = new Promise(resolve => fx.addEventListener('click', () => {
      requestAnimationFrame(() => resolve(fx.getBoundingClientRect()));
    }, {once:true}));
    fx.click();
    const after = await firstFrame;
    check(scb.offsetHeight && buttons[1].getAttribute('aria-pressed') === 'true', 'Fx keeps benchmark selection');
    check(before.x === after.x && before.y === after.y, 'Task button moved');
    const result = board.querySelector('#scores-C [data-skill="fx"]');
    check(fx.getAttribute('aria-pressed') === 'true' && result.offsetHeight, 'Fx ranking');
    result.querySelector('summary').click();
    toggleLanguage(picker, 'ru');
    check(result.open && result.querySelector('.run p [lang="ru"]').offsetHeight, 'Разбор на русском');
    toggleLanguage(picker, 'en');
    await navigate('#top');
    check(englishQuery.offsetHeight && englishQuery.value === 'D11.2', 'Search after leaderboard');
    report.textContent = 'PASS — ценности, поиск, фильтр, комментарии и рейтинг проверены';
    report.style.background = '#0f6857';
  } catch (error) {
    report.textContent = 'FAIL — ' + error.message;
  }
})();
</script>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Новый HTML-файл вне проекта")
    output = parser.parse_args().output
    if output.resolve().is_relative_to(ROOT) or output.suffix != ".html":
        parser.error("Укажи новый файл .html за пределами проекта")
    guide = (ROOT / "guide.html").read_text(encoding="utf-8")
    if guide.count("</body>") != 1:
        parser.error("Проверь разметку guide.html")
    with output.open("x", encoding="utf-8") as file:
        file.write(guide.replace("</body>", PROBE + "</body>"))
    print(f"Открой в браузере {output} и проверь результат вверху страницы.")


if __name__ == "__main__":
    main()
