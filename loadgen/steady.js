// Steady traffic. RATE requests per second for DURATION.
import http from 'k6/http';

const BASE = __ENV.BASE_URL || 'http://api-service:8000';

export const options = {
  scenarios: {
    steady: {
      executor: 'constant-arrival-rate',
      rate: parseInt(__ENV.RATE || '20'),
      timeUnit: '1s',
      duration: __ENV.DURATION || '30m',
      preAllocatedVUs: 50,
      maxVUs: 300,
    },
  },
};

const rand = (n) => Math.floor(Math.random() * n);

export default function () {
  const r = Math.random();
  const params = { timeout: '5s', headers: { 'Content-Type': 'application/json' } };
  if (r < 0.5) {
    http.get(`${BASE}/products/${1 + rand(5000)}`, params);
  } else if (r < 0.8) {
    http.get(`${BASE}/orders?customer_id=${rand(50000)}`, params);
  } else {
    http.post(`${BASE}/orders`, JSON.stringify({ customer_id: rand(50000), product_id: 1 + rand(5000) }), params);
  }
}
