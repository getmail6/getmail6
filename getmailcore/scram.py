# -*- coding: utf-8 -*-
# docs/COPYING 2a + DRY: https://github.com/getmail6/getmail6
# Please refer to the git history regarding who changed what and when in this file.

'''SCRAM client (RFC 5802, RFC 7677) using only the standard library.

Channel binding (the -PLUS variants) is not implemented.
'''

import base64
import hashlib
import hmac
import secrets
import stringprep
import unicodedata

# strongest first
MECHANISMS = {
    'SCRAM-SHA-512': 'sha512',
    'SCRAM-SHA-256': 'sha256',
    'SCRAM-SHA-1': 'sha1',
}
MIN_ITERATIONS = 4096       # RFC 5802 5.1, RFC 7677 4
MAX_ITERATIONS = 10000000   # a hostile server must not keep us busy forever


class ScramError(Exception):
    pass


def choose_mechanism(offered):
    '''Return the strongest mechanism both sides support.'''
    offered = {m.upper() for m in offered}
    for mech in MECHANISMS:
        if mech in offered:
            return mech
    raise ScramError('server offers no supported SCRAM mechanism')


def saslprep(s):
    '''RFC 4013 (query strings: unassigned code points are allowed).'''
    if s.isascii() and s.isprintable():
        return s
    s = ''.join(' ' if stringprep.in_table_c12(c) else c
                for c in s if not stringprep.in_table_b1(c))
    s = unicodedata.ucd_3_2_0.normalize('NFKC', s)
    prohibited = (
        stringprep.in_table_c12, stringprep.in_table_c21_c22,
        stringprep.in_table_c3, stringprep.in_table_c4,
        stringprep.in_table_c5, stringprep.in_table_c6,
        stringprep.in_table_c7, stringprep.in_table_c8,
        stringprep.in_table_c9,
    )
    if any(t(c) for c in s for t in prohibited):
        raise ScramError('prohibited character in user name or password')
    if any(stringprep.in_table_d1(c) for c in s):
        if (any(stringprep.in_table_d2(c) for c in s)
                or not stringprep.in_table_d1(s[0])
                or not stringprep.in_table_d1(s[-1])):
            raise ScramError('invalid bidirectional text in user name or password')
    return s


class ScramClient:
    '''One authentication exchange.  Call it with each decoded server
    challenge; it returns the raw bytes to send back, or None to abort the
    exchange (the convention of imaplib's authenticate()).  Call check() when
    the exchange is over: it raises ScramError if the exchange was aborted or
    if the server has not proved that it knows the password.
    '''
    def __init__(self, mechanism, username, password, nonce=None):
        self.hash = MECHANISMS[mechanism]
        self.password = saslprep(password).encode('utf-8')
        user = saslprep(username).replace('=', '=3D').replace(',', '=2C')
        self.nonce = nonce or secrets.token_urlsafe(24)
        self.first_bare = 'n=%s,r=%s' % (user, self.nonce)
        self.verified = False
        self.error = None
        self._server_signature = None
        self._steps = [self._first, self._final, self._verify]

    def __call__(self, challenge):
        try:
            if not self._steps:
                raise ScramError('unexpected extra challenge from server')
            try:
                challenge = challenge.decode('utf-8')
            except UnicodeDecodeError as o:
                raise ScramError('malformed server challenge') from o
            return self._steps.pop(0)(challenge).encode('utf-8')
        except ScramError as o:
            # Don't raise here: the server is still waiting for a reply.  Returning
            # None makes the caller cancel the exchange with '*'; check() raises
            # the error afterwards.
            self.error = o
            self.verified = False
            return None

    def check(self):
        if self.error:
            raise self.error
        if not self.verified:
            raise ScramError('server did not prove that it knows the password')

    def _hmac(self, key, msg):
        return hmac.new(key, msg, self.hash).digest()

    @staticmethod
    def _parse(msg):
        attrs = dict(a.split('=', 1) for a in msg.split(',') if '=' in a)
        if 'e' in attrs:
            raise ScramError('server reported: %s' % attrs['e'])
        if 'm' in attrs:
            raise ScramError('server requires an unsupported extension')
        return attrs

    def _first(self, _):
        return 'n,,' + self.first_bare

    def _final(self, server_first):
        attrs = self._parse(server_first)
        try:
            nonce = attrs['r']
            salt = base64.b64decode(attrs['s'], validate=True)
            iterations = int(attrs['i'])
        except (KeyError, ValueError) as o:
            raise ScramError('malformed server challenge') from o
        if not nonce.startswith(self.nonce) or nonce == self.nonce:
            raise ScramError('server returned a wrong nonce')
        if not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
            raise ScramError('unacceptable iteration count %d' % iterations)
        salted = hashlib.pbkdf2_hmac(self.hash, self.password, salt, iterations)
        client_key = self._hmac(salted, b'Client Key')
        stored_key = hashlib.new(self.hash, client_key).digest()
        without_proof = 'c=biws,r=' + nonce     # biws = base64('n,,')
        auth_message = '%s,%s,%s' % (
            self.first_bare, server_first, without_proof)
        auth_message = auth_message.encode('utf-8')
        signature = self._hmac(stored_key, auth_message)
        proof = bytes(a ^ b for a, b in zip(client_key, signature))
        self._server_signature = self._hmac(
            self._hmac(salted, b'Server Key'), auth_message)
        return '%s,p=%s' % (without_proof, base64.b64encode(proof).decode())

    def _verify(self, server_final):
        try:
            signature = base64.b64decode(self._parse(server_final)['v'], validate=True)
        except (KeyError, ValueError) as o:
            raise ScramError('malformed final server message') from o
        if not hmac.compare_digest(signature, self._server_signature):
            raise ScramError('wrong server signature')
        self.verified = True
        return ''
