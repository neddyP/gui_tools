// Pages tell the test server what really happened, so tests never have to trust the code they are testing.
function report(kind, data = {}) {
  fetch('/report', {method: 'POST', body: JSON.stringify({kind, ...data, sent: performance.timeOrigin + performance.now()})});
}
addEventListener('load', () => report('loaded', {page: location.pathname}));
