// Shows what a Save button is doing next to the button, where the user is looking:
// the current step with a spinner, the seconds taken once it passes 3 s, then the result.
// While a save runs, leaving the page asks for confirmation.
(function () {
  function createSaveStatus(btn, statusEl) {
    var timer = null;
    var started = 0;
    var stepText = '';
    var label = btn.textContent;

    function guard(e) { e.preventDefault(); e.returnValue = ''; }
    function render() {
      var secs = Math.floor((Date.now() - started) / 1000);
      var text = stepText;
      if (secs >= 3) text += ' ' + secs + 's';
      if (secs >= 20) text += ' – still working, please keep this page open';
      statusEl.textContent = text;
    }
    function stop() {
      clearInterval(timer);
      timer = null;
      window.removeEventListener('beforeunload', guard);
      btn.classList.remove('busy');
    }
    function show(type, text) {
      statusEl.className = 'save-status ' + type;
      statusEl.textContent = text;
    }

    return {
      start: function (text) {
        started = Date.now();
        btn.disabled = true;
        btn.classList.add('busy');
        btn.textContent = 'Saving...';
        statusEl.className = 'save-status busy';
        window.addEventListener('beforeunload', guard);
        stepText = text;
        render();
        clearInterval(timer);
        timer = setInterval(render, 1000);
      },
      step: function (text) { stepText = text; render(); },
      // Saved: the button stays disabled so the same record is not saved twice
      done: function (text) { stop(); show('success', '✓ ' + text); },
      warn: function (text) { stop(); show('warning', '⚠ ' + text); },
      // Not saved: the button comes back so the user can fix and retry
      fail: function (text) {
        stop();
        btn.disabled = false;
        btn.textContent = label;
        show('error', '✕ ' + text);
      }
    };
  }

  // Scroll the first highlighted (invalid) field into view and focus its input
  function showFirstInvalid() {
    var field = document.querySelector('.field.invalid');
    if (!field) return;
    field.scrollIntoView({behavior: 'smooth', block: 'center'});
    var input = field.querySelector('input, select, textarea');
    if (input) input.focus({preventScroll: true});
  }

  window.createSaveStatus = createSaveStatus;
  window.showFirstInvalid = showFirstInvalid;
})();
