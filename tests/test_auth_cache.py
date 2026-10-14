import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

import auth_cache
import sdwan_api
from test_sdwan_auth import FakeResponse, make_jwt


class AuthCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch('auth_cache.CACHE_DIR', Path(self.temp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config = {
            'vmanage_host': 'https://manager.example.com',
            'keyring_service': 'test-service', 'keyring_id': 'user',
            'requires_pin': True,
        }
        self.cache = auth_cache.AuthCache(self.config)
        self.session = requests.Session()
        self.session.headers['Authorization'] = 'Bearer ' + make_jwt(exp=time.time() + 1800)
        self.session.headers['X-XSRF-TOKEN'] = 'csrf'

    def test_round_trip_and_account_isolation(self):
        self.cache.save(self.session, time.time())
        restored = requests.Session()
        self.assertTrue(self.cache.restore(restored))
        self.assertEqual(restored.headers['Authorization'], self.session.headers['Authorization'])
        self.assertEqual(restored.headers['X-XSRF-TOKEN'], 'csrf')
        for key, value in [('keyring_id', 'other'), ('vmanage_host', 'https://other.example.com'),
                           ('keyring_service', 'other')]:
            config = dict(self.config, **{key: value})
            self.assertFalse(auth_cache.AuthCache(config).restore(requests.Session()))
        if os.name != 'nt':
            self.assertEqual(self.cache.path.stat().st_mode & 0o777, 0o600)
        content = self.cache.path.read_text()
        self.assertNotIn('password', content)
        self.assertNotIn('pin', content)

    def test_cookie_session_round_trip_preserves_scope(self):
        self.session.headers.pop('Authorization')
        self.session.cookies.set('JSESSIONID', 'cookie', domain='manager.example.com', path='/', secure=True)
        self.cache.save(self.session, time.time())
        restored = requests.Session()
        self.assertTrue(self.cache.restore(restored))
        cookie = list(restored.cookies)[0]
        self.assertEqual((cookie.name, cookie.value, cookie.domain, cookie.path, cookie.secure),
                         ('JSESSIONID', 'cookie', 'manager.example.com', '/', True))

    def test_age_limit_and_expiry_margin(self):
        now = time.time()
        self.cache.save(self.session, now)
        with patch('auth_cache.time.time', return_value=now + 1500):
            self.assertFalse(self.cache.restore(requests.Session()))
        self.session.headers['Authorization'] = 'Bearer ' + make_jwt(exp=now + 600)
        self.cache.save(self.session, now)
        with patch('auth_cache.time.time', return_value=now + 301):
            self.assertFalse(self.cache.restore(requests.Session()))

    def test_corrupt_cache_ignored_and_disabled_cache_not_used(self):
        self.cache.path.write_text('{bad json')
        self.assertFalse(self.cache.restore(requests.Session()))
        self.cache.save(self.session, time.time())
        disabled = auth_cache.AuthCache(dict(self.config, auth_cache=False))
        self.assertFalse(disabled.restore(requests.Session()))

    def test_cache_hit_skips_password_and_pin_and_keeps_original_age(self):
        self.cache.save(self.session, time.time())
        before = self.cache.path.read_text()
        session = requests.Session()
        session.get = Mock(return_value=FakeResponse(payload={'data': [{'system-ip': '192.0.2.1'}]}))
        with patch('sdwan_api.requests.Session', return_value=session), \
             patch('sdwan_api.keyring.get_password') as secret, \
             patch('sdwan_api.getpass.getpass') as pin, \
             patch('sdwan_api._jwt_login') as login:
            result, devices = sdwan_api.authenticate(self.config)
        self.assertIs(result, session)
        self.assertEqual(devices, [{'system-ip': '192.0.2.1'}])
        secret.assert_not_called()
        pin.assert_not_called()
        login.assert_not_called()
        self.assertEqual(self.cache.path.read_text(), before)

    def test_rejected_cache_prompts_once_and_replaces_cache(self):
        self.cache.save(self.session, time.time())
        for rejection in [FakeResponse(401), FakeResponse(403), FakeResponse(302),
                          FakeResponse(text='<html>login</html>')]:
            session = requests.Session()
            session.get = Mock(side_effect=[rejection, FakeResponse(payload={'data': []})])
            def login(s, *_args, **_kwargs):
                s.headers['Authorization'] = 'Bearer ' + make_jwt(exp=time.time()+1800, sub='fresh')
                return sdwan_api.AuthResult(True, False, 'ok', 200)
            with patch('sdwan_api.requests.Session', return_value=session), \
                 patch('sdwan_api.keyring.get_password', return_value='secret'), \
                 patch('sdwan_api.getpass.getpass', return_value='123') as pin, \
                 patch('sdwan_api._jwt_login', side_effect=login) as jwt:
                sdwan_api.authenticate(self.config)
            pin.assert_called_once()
            jwt.assert_called_once()
            self.assertEqual(session.get.call_count, 2)
            self.assertIn('Authorization', json.loads(self.cache.path.read_text())['headers'])

    def test_first_cookie_login_is_reused_by_next_script(self):
        first = requests.Session()
        first.get = Mock(return_value=FakeResponse(payload={'data': []}))
        second = requests.Session()
        second.get = Mock(return_value=FakeResponse(payload={'data': []}))
        def cookie_login(session, *_args):
            session.cookies.set('JSESSIONID', 'cookie', domain='manager.example.com', path='/')
            session.headers['X-XSRF-TOKEN'] = 'csrf'
        with patch('sdwan_api.requests.Session', side_effect=[first, second]), \
             patch('sdwan_api.keyring.get_password', return_value='secret') as secret, \
             patch('sdwan_api.getpass.getpass', return_value='123') as pin, \
             patch('sdwan_api._jwt_login', return_value=sdwan_api.AuthResult(False, True, 'unsupported', 404)) as jwt, \
             patch('sdwan_api._session_login_and_xsrf', side_effect=cookie_login) as fallback:
            sdwan_api.authenticate(self.config)
            sdwan_api.authenticate(self.config)
        pin.assert_called_once()
        secret.assert_called_once()
        jwt.assert_called_once()
        fallback.assert_called_once()
        self.assertEqual(second.cookies.get('JSESSIONID'), 'cookie')
        self.assertEqual(second.headers['X-XSRF-TOKEN'], 'csrf')

    def test_shorter_requested_duration_and_cookie_expiry(self):
        now = time.time()
        self.cache.save(self.session, now)
        shorter = auth_cache.AuthCache(dict(self.config, jwt_duration=600))
        with patch('auth_cache.time.time', return_value=now + 301):
            self.assertFalse(shorter.restore(requests.Session()))
        self.session.headers.pop('Authorization')
        self.session.cookies.set('JSESSIONID', 'cookie', expires=int(now+600))
        self.cache.save(self.session, now)
        with patch('auth_cache.time.time', return_value=now + 301):
            self.assertFalse(self.cache.restore(requests.Session()))

    def test_server_failure_does_not_trigger_login(self):
        self.cache.save(self.session, time.time())
        session = requests.Session()
        session.get = Mock(return_value=FakeResponse(503))
        with patch('sdwan_api.requests.Session', return_value=session), \
             patch('sdwan_api.getpass.getpass') as pin, \
             patch('sdwan_api._jwt_login') as login:
            with self.assertRaises(SystemExit):
                sdwan_api.authenticate(self.config)
        pin.assert_not_called()
        login.assert_not_called()

    def test_expired_cache_logs_in_and_401_callback_updates_cache(self):
        now = time.time()
        self.cache.path.write_text(json.dumps({'created_at': now-1600, 'reuse_until': now-100}))
        session = requests.Session()
        session.get = Mock(return_value=FakeResponse(payload={'data': []}))
        def login(s, *_args, **_kwargs):
            s.headers['Authorization'] = 'Bearer ' + make_jwt(exp=time.time()+1800)
            return sdwan_api.AuthResult(True, False, 'ok', 200)
        with patch('sdwan_api.requests.Session', return_value=session), \
             patch('sdwan_api.keyring.get_password', return_value='secret'), \
             patch('sdwan_api.getpass.getpass', return_value='123') as pin, \
             patch('sdwan_api._jwt_login', side_effect=login):
            sdwan_api.authenticate(self.config)
            first = json.loads(self.cache.path.read_text())['created_at']
            self.assertTrue(session._sdwan_reauthenticate())
        self.assertEqual(pin.call_count, 2)
        self.assertGreaterEqual(json.loads(self.cache.path.read_text())['created_at'], first)


if __name__ == '__main__':
    unittest.main()
