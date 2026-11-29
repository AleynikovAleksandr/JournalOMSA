(function (global) {
  'use strict';

  const POLL_INTERVAL_MS = 10 * 1000;
  const STORE_KEY = 'omsa_shown_notifications';
  const LAST_SHOWN_AT_KEY = 'omsa_last_notification_display_at';
  const STORE_LIMIT = 500;

  class ShownStore {
    constructor() {
      this.ids = [];
      try {
        const raw = global.localStorage.getItem(STORE_KEY);
        this.ids = raw ? JSON.parse(raw) : [];
      } catch (e) {
        this.ids = [];
      }
      this.set = new Set(this.ids);
      this.lastDisplayedAt = this.readLastDisplayedAt();
    }
    readLastDisplayedAt() {
      try {
        const value = Number(global.localStorage.getItem(LAST_SHOWN_AT_KEY));
        return Number.isFinite(value) && value > 0 ? value : 0;
      } catch (e) { return 0; }
    }
    markDisplayed(timestamp) {
      this.lastDisplayedAt = timestamp;
      try { global.localStorage.setItem(LAST_SHOWN_AT_KEY, String(timestamp)); } catch (e) {}
    }
    has(id) { return this.set.has(id); }
    add(id) {
      if (this.set.has(id)) return;
      this.set.add(id);
      this.ids.push(id);
      if (this.ids.length > STORE_LIMIT) this.ids = this.ids.slice(-STORE_LIMIT);
      try { global.localStorage.setItem(STORE_KEY, JSON.stringify(this.ids)); } catch (e) {}
    }
  }

  class RealtimeChannel {
    constructor(api, onNotify, onStateChange) {
      this.api = api;
      this.onNotify = onNotify;
      this.onStateChange = onStateChange;
      this.ws = null;
      this.retryMs = 2000;
      this.stopped = false;
    }

    async connect() {
      if (this.stopped || !('WebSocket' in global)) return;
      let token;
      try {
        token = await this.api.accessToken();
      } catch (e) {
        this.scheduleReconnect();
        return;
      }
      const scheme = global.location.protocol === 'https:' ? 'wss://' : 'ws://';
      const ws = new WebSocket(scheme + global.location.host + '/ws');
      this.ws = ws;
      ws.addEventListener('open', () => ws.send(JSON.stringify({ token })));
      ws.addEventListener('message', (event) => {
        let data = null;
        try { data = JSON.parse(event.data); } catch (e) { return; }
        if (data.type === 'ready') {
          this.retryMs = 2000;
          this.onStateChange(true);
          this.onNotify();
        }
        if (data.type === 'notifications') this.onNotify();
      });
      ws.addEventListener('close', (event) => {
        this.ws = null;
        this.onStateChange(false);
        if (event.code === 4003) this.api.token = null;
        this.scheduleReconnect();
      });
    }

    scheduleReconnect() {
      if (this.stopped) return;
      const delay = this.retryMs;
      this.retryMs = Math.min(this.retryMs * 2, 60000);
      setTimeout(() => this.connect(), delay);
    }
  }

  class NotificationCenter {
    constructor(api) {
      this.api = api;
      this.shown = new ShownStore();
      this.channel = new RealtimeChannel(
        api,
        () => this.poll(),
        (connected) => this.setPollingFallback(!connected),
      );
      this.polling = false;
      this.pollTimer = null;
      this.workerRegistration = null;
      this.intervalSeconds = 60;
      this.deliveryConfigLoadedAt = 0;
      this.queue = [];
      this.queuedIds = new Set();
      this.queueTimer = null;
      this.displaying = false;
    }

    static permission() {
      if (!('Notification' in global)) return 'unsupported';
      return global.Notification.permission;
    }

    async start() {
      await this.loadDeliveryConfig();
      if (NotificationCenter.permission() === 'granted' && 'serviceWorker' in navigator) {
        this.getWorker().then((registration) => registration.update()).catch(() => {});
      }
      this.subscribe();
      this.setPollingFallback(true);
      await this.poll();
      this.channel.connect();
    }

    setPollingFallback(enabled) {
      if (enabled && this.pollTimer === null) {
        this.pollTimer = setInterval(() => this.poll(), POLL_INTERVAL_MS);
      } else if (!enabled && this.pollTimer !== null) {
        clearInterval(this.pollTimer);
        this.pollTimer = null;
      }
    }

    async subscribe() {
      const permission = NotificationCenter.permission();
      this.api.post('/api/notifications/subscribe', { permission }).catch(() => {});
      if (permission !== 'granted') {
        if (permission === 'denied') this.api.del('/api/auth/push-subscribe').catch(() => {});
        return;
      }
      if (!('serviceWorker' in navigator) || !('PushManager' in global)) return;
      try {
        const config = await this.api.get('/api/notifications/push-config');
        if (!config.enabled || !config.public_key) return;
        const worker = await this.getWorker();
        const key = this.decodeKey(config.public_key);
        let subscription = await worker.pushManager.getSubscription();
        if (subscription && subscription.options && subscription.options.applicationServerKey) {
          const current = new Uint8Array(subscription.options.applicationServerKey);
          if (current.length !== key.length || current.some((byte, i) => byte !== key[i])) {
            await subscription.unsubscribe();
            subscription = null;
          }
        }
        if (!subscription) {
          subscription = await worker.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
        }
        const details = subscription.toJSON();
        await this.api.post('/api/auth/push-subscribe', {
          endpoint: details.endpoint, p256dh: details.keys.p256dh, auth: details.keys.auth,
        });
      } catch (e) {}
    }

    getWorker() {
      if (!this.workerRegistration) {
        this.workerRegistration = navigator.serviceWorker.register('/notification-sw.js', { scope: '/' })
          .catch((error) => { this.workerRegistration = null; throw error; });
      }
      return this.workerRegistration;
    }

    decodeKey(encoded) {
      const padded = encoded.replace(/-/g, '+').replace(/_/g, '/').padEnd(Math.ceil(encoded.length / 4) * 4, '=');
      return Uint8Array.from(global.atob(padded), (char) => char.charCodeAt(0));
    }

    async poll() {
      if (this.polling) return;
      this.polling = true;
      try {
        if (Date.now() - this.deliveryConfigLoadedAt > 15000) await this.loadDeliveryConfig();
        const list = await this.api.get('/api/notifications/pending');
        list.forEach((item) => {
          if (this.shown.has(item.id) || this.queuedIds.has(item.id)) return;
          this.queue.push(item);
          this.queuedIds.add(item.id);
        });
        this.queue.sort((a, b) => String(a.fire_at).localeCompare(String(b.fire_at)) || a.id - b.id);
        this.pumpQueue();
      } catch (e) {
      } finally {
        this.polling = false;
      }
    }

    async loadDeliveryConfig() {
      const previousInterval = this.intervalSeconds;
      try {
        const config = await this.api.get('/api/notifications/delivery-config');
        const interval = Number(config.interval_seconds);
        if (Number.isInteger(interval) && interval >= 0 && interval <= 86399) {
          this.intervalSeconds = interval;
        }
      } catch (e) {
      } finally {
        this.deliveryConfigLoadedAt = Date.now();
      }
      if (this.intervalSeconds !== previousInterval && this.queueTimer !== null) {
        clearTimeout(this.queueTimer);
        this.queueTimer = null;
        this.pumpQueue();
      }
    }

    async pumpQueue() {
      if (this.displaying || this.queueTimer !== null || !this.queue.length) return;
      while (this.queue.length && this.shown.has(this.queue[0].id)) {
        const old = this.queue.shift();
        this.queuedIds.delete(old.id);
      }
      if (!this.queue.length) return;
      const persistedLastAt = this.shown.readLastDisplayedAt();
      const lastDisplayedAt = Math.max(this.shown.lastDisplayedAt, persistedLastAt);
      const waitMs = lastDisplayedAt + this.intervalSeconds * 1000 - Date.now();
      if (waitMs > 0) {
        this.queueTimer = setTimeout(() => {
          this.queueTimer = null;
          this.pumpQueue();
        }, waitMs);
        return;
      }
      this.displaying = true;
      const item = this.queue.shift();
      this.queuedIds.delete(item.id);
      try {
        if (await this.display(item)) {
          this.shown.add(item.id);
          this.shown.markDisplayed(Date.now());
        }
      } finally {
        this.displaying = false;
        this.pumpQueue();
      }
    }

    async display(n) {
      return NotificationCenter.permission() === 'granted' && await this.showSystem(n);
    }

    async showSystem(n) {
      if (!('serviceWorker' in navigator)) return false;
      try {
        const worker = await this.getWorker();
        await worker.showNotification(n.title, {
          body: n.body,
          tag: 'omsa-' + n.id,
          requireInteraction: true,
          silent: false,
          icon: n.icon,
          badge: n.icon,
          actions: n.actions,
          data: { url: new URL(n.url, global.location.origin).href, notification_id: n.id },
        });
        return true;
      } catch (e) { return false; }
    }

    async ack(n) {
      try {
        await this.api.post('/api/notifications/' + n.id + '/ack');
        this.shown.add(n.id);
        return true;
      } catch (e) {
        return false;
      }
    }
  }

  global.OMSA.NotificationCenter = NotificationCenter;
})(window);
