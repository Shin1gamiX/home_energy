// Only served on the loopback gallery. Reuse the dialog without submitting the form.
(() => {
  'use strict';
  const params = new URLSearchParams(location.search);
  const lang = params.get('lang');
  const theme = params.get('theme');
  try {
    if (['en', 'el', 'ru'].includes(lang)) localStorage.setItem('homeenergy-language', lang);
    if (['light', 'dark'].includes(theme)) localStorage.setItem('homeenergy-theme', theme);
  } catch { /* The page controls still work without saved preferences. */ }

  const copy = {
    en: ['Sign-in preview', 'Select a card to replay it. Results close after 2 seconds or when you tap outside.'],
    el: ['Προεπισκόπηση σύνδεσης', 'Επιλέξτε μια κάρτα για δοκιμή. Το αποτέλεσμα κλείνει μετά από 2 δευτερόλεπτα ή με ένα πάτημα έξω από το παράθυρο.'],
    ru: ['Предпросмотр входа', 'Выберите карточку для просмотра. Результат закроется через 2 секунды или при нажатии за пределами окна.']
  };
  window.previewSignIn = show => {
    const dialog = document.getElementById('signin-status');
    const gallery = document.createElement('section');
    gallery.className = 'signin-gallery';
    const heading = document.createElement('h1');
    const hint = document.createElement('p');
    const grid = document.createElement('div');
    grid.className = 'signin-grid';
    gallery.append(heading, hint, grid);
    document.getElementById('connecting').replaceWith(gallery);
    let active;
    for (const card of dialog.querySelectorAll('.auth-state')) {
      const sample = card.cloneNode(true);
      sample.hidden = false;
      const play = document.createElement('button');
      play.type = 'button';
      const title = sample.querySelector('h2');
      title.id = 'preview-' + sample.dataset.state;
      play.setAttribute('aria-labelledby', title.id);
      play.addEventListener('click', () => {
        active = play;
        show(sample.dataset.state);
        if (sample.dataset.state === 'pending') setTimeout(() => show('granted'), 3000);
      });
      sample.append(play);
      grid.append(sample);
    }
    dialog.addEventListener('close', () => active?.focus({preventScroll: true}));
    function translate() {
      [heading.textContent, hint.textContent] = copy[document.documentElement.lang] || copy.en;
    }
    translate();
    window.addEventListener('languagechange', translate);
  };
})();
