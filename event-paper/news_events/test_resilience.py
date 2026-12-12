import email.utils
import errno
import socket
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from . import feeds
from .feeds import Result, SOURCES
from .monitor import NewsMonitor
from .test_news import T, UP, story


class SlowSourceTests(unittest.TestCase):
    def test_fast_source_delivers_and_polls_again_while_sibling_is_stuck(self):
        sec, delayed = SOURCES[:2]
        clock = [T]
        gate = threading.Event()
        stuck = threading.Event()
        calls = {sec.id:0,delayed.id:0}
        stopping = threading.Event()
        def feed(source, *_):
            calls[source.id] += 1
            if calls[source.id] == 1:
                return Result(())
            if source == delayed:
                stuck.set()
                gate.wait(4)
                raise URLError(OSError(errno.ENETUNREACH, "network is unreachable"))
            return Result((story(sec, "one", UP, T+1000),))
        with tempfile.TemporaryDirectory() as folder:
            monitor = NewsMonitor(folder,sources=(sec,delayed),fetcher=feed,clock=lambda:clock[0],poll_ms=1000)
            try:
                self.assertFalse(monitor.poll())
                clock[0] += 1000
                def pump(predicate):
                    deadline = time.monotonic()+1.2
                    while time.monotonic()<deadline:
                        output=monitor.poll_ready()
                        if predicate(output):
                            return output
                        monitor.wait_ready(stopping,.05)
                    self.fail("healthy source waited on the blocked sibling")
                result=pump(lambda rows: rows and stuck.is_set())
                self.assertEqual(result[0]["direction"],"up")
                clock[0] += 1000
                pump(lambda rows: rows and calls[sec.id]>=3)
                self.assertEqual(calls[delayed.id],2)
                # The blocked callback can no longer write SQLite after the owner closes.
                monitor.close()
                self.assertFalse(monitor.poll_ready())
                sibling_state=next(f for f in monitor.snapshot()["feeds"] if f["id"]==delayed.id)
                self.assertEqual(sibling_state["failures"],0)
            finally:
                gate.set()
                monitor.close()
            restarted=NewsMonitor(folder,sources=(sec,),fetcher=lambda *_:Result(()),clock=lambda:clock[0],poll_ms=1000)
            try:
                self.assertFalse(restarted.poll())
                self.assertEqual(len(restarted.snapshot()['events']),1)
            finally:
                restarted.close()

    def test_restart_at_identical_clock_cannot_redeliver_prior_process(self):
        sec = SOURCES[0]
        moment=[T]
        items=[]
        with tempfile.TemporaryDirectory() as folder:
            def new():
                return NewsMonitor(folder,sources=(sec,),fetcher=lambda *_:Result(tuple(items)),clock=lambda:moment[0],poll_ms=1000)
            first=new()
            first.poll()
            moment[0]+=1000
            items.append(story(sec,"first",UP,moment[0]))
            self.assertTrue(first.poll())
            first.close()
            second=new()
            try:
                self.assertFalse(second.poll_ready())
                self.assertEqual(len(second.snapshot()['events']),1)
            finally:
                second.close()

    def test_backoff_recovers_and_honours_http_date(self):
        sec = SOURCES[0]
        moment=[T]
        failure=URLError(OSError(errno.ENETUNREACH,"unreachable"))
        read=Mock(side_effect=[failure,failure,Result(()),
            HTTPError(sec.url,429,"busy",{"Retry-After":email.utils.formatdate((T+900000)/1000,usegmt=True)},None),
            Result(())])
        with tempfile.TemporaryDirectory() as folder:
            monitor=NewsMonitor(folder,sources=(sec,),clock=lambda:moment[0],fetcher=read)
            try:
                monitor.poll()
                self.assertEqual(monitor.snapshot()['feeds'][0]['next_check'],T+15000)
                moment[0]+=14999
                monitor.poll()
                self.assertEqual(read.call_count,1)
                moment[0]+=1
                monitor.poll()
                self.assertEqual(monitor.snapshot()['feeds'][0]['next_check'],T+45000)
                moment[0]=T+45000
                monitor.poll()
                self.assertEqual(monitor.snapshot()['feeds'][0]['failures'],0)
                moment[0]+=60000
                monitor.poll()
                self.assertEqual(monitor.snapshot()['feeds'][0]['next_check'],T+900000)
                moment[0]=T+900000
                monitor.poll()
                self.assertTrue(monitor.snapshot()['feeds'][0]['ok'])
            finally:
                monitor.close()


class TransportTests(unittest.TestCase):
    def test_temporary_network_error_has_exactly_one_fallback(self):
        retryable=URLError(OSError(errno.ENETUNREACH,"unreachable"))
        with patch.object(feeds,"_request",side_effect=[retryable,Result(())]) as fetch:
            self.assertEqual(feeds.fetch(SOURCES[0]),Result(()))
            self.assertEqual(fetch.call_count,2)
            self.assertIs(fetch.call_args_list[0].args[2],feeds.urlopen)
            self.assertIsNot(fetch.call_args_list[1].args[2],feeds.urlopen)
        with patch.object(feeds,"_request",side_effect=retryable) as fetch:
            with self.assertRaises(URLError):
                feeds.fetch(SOURCES[0])
            self.assertEqual(fetch.call_count,2)

    def test_http_limit_and_tls_errors_do_not_fallback(self):
        for error in [HTTPError(SOURCES[0].url,429,"busy",{},None),
                      URLError(ssl.SSLCertVerificationError("untrusted"))]:
            with patch.object(feeds,"_request",side_effect=error) as fetch:
                with self.assertRaises(OSError):
                    feeds.fetch(SOURCES[0])
                self.assertEqual(fetch.call_count,1)

    def test_ipv4_opener_dials_only_ipv4_and_keeps_ssl_verification(self):
        with patch.object(socket,"getaddrinfo",return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,"",("127.0.0.1",443))]) as resolver:
            with patch.object(socket,"socket") as sock:
                conn=feeds._IPv4Connection("status.coinbase.com",timeout=4)
                self.assertTrue(conn._context.check_hostname)
                self.assertEqual(conn._context.verify_mode,ssl.CERT_REQUIRED)
                conn._create_connection(("status.coinbase.com",443),4)
                resolver.assert_called_once_with("status.coinbase.com",443,socket.AF_INET,socket.SOCK_STREAM)
                sock.return_value.connect.assert_called_once_with(("127.0.0.1",443))
