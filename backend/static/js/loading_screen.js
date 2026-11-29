(function () {
  'use strict';

  const key = 'omsa-show-loading-after-login';
  const minVisibleMs = 280;
  const fadeOutMs = 180;
  let active = false;
  try {
    active = window.sessionStorage.getItem(key) === '1';
    window.sessionStorage.removeItem(key);
  } catch (error) {
    active = false;
  }

  const shownAt = active ? Date.now() : 0;
  window.OMSA_LOGIN_LOADING = {
    active,
    hiding: false,
    hide() {
      if (!this.active || this.hiding) return;
      this.hiding = true;

      const waitMs = Math.max(0, minVisibleMs - (Date.now() - shownAt));
      window.setTimeout(() => {
        document.documentElement.classList.add('is-login-loading-hiding');
        window.setTimeout(() => {
          this.active = false;
          this.hiding = false;
          document.documentElement.classList.remove('is-login-loading', 'is-login-loading-hiding');
        }, fadeOutMs);
      }, waitMs);
    },
  };

  if (active) document.documentElement.classList.add('is-login-loading');
})();
