"""Offline clients for the public teaching examples S1–S6, F1–F3 and T1–T4."""

import asyncio
import unittest


class BehaviorControls(unittest.TestCase):
    def check(self, client, solution, expected, *defects):
        self.assertEqual(client(solution), expected)
        for broken, observed in defects:
            with self.subTest(defect=broken.__name__):
                actual = client(broken)
                self.assertEqual(actual, observed)
                self.assertNotEqual(actual, expected)

    def test_s1_every_split_and_pending_page(self):
        stream = b"AaAbBc"
        pages = [b"Aa", b"Ab", b"Bc"]
        for cut in range(1, len(stream) + 1):
            with self.subTest(cut=cut):
                chunks = [stream[:cut], stream[cut:]] if cut < len(stream) else [stream]
                self.check(lambda printer: asyncio.run(print_with_hold(printer, chunks, b"Ab")),
                           Printer, (([b"Aa"], []), (pages, ["A", "B"], None)),
                           (EarlyReceipt, (([b"Aa"], ["A"]), (pages, ["A", "B"], None))))

    def test_s2_restart_before_boundary_and_reject_next_order(self):
        def client(printer):
            return asyncio.run(print_with_hold(printer, [b"AaAbBc"], b"Bc", saved=b"AaAb", reject=True))

        pages = [b"Aa", b"Ab"]
        self.check(client, Printer, ((pages, ["A"]), (pages, ["A"], "rejected Bc")),
                   (LateReceipt, ((pages, []), (pages, [], "rejected Bc"))))

    def test_s3_rejected_last_page_and_lost_reply(self):
        def client(printer):
            return asyncio.run(print_with_hold(printer, [b"AaAbBc"], b"Ab", saved=b"Aa", reject=True))

        self.check(client, Printer, (([b"Aa"], []), ([b"Aa"], [], "rejected Ab")),
                   (EarlyReceipt, (([b"Aa"], ["A"]), ([b"Aa"], ["A"], "rejected Ab"))))
        recovered = [b"Aa", b"Ab", b"Bc"], ["A", "B"]
        duplicated = [b"Aa", b"Ab", b"Aa", b"Ab", b"Bc"], ["A", "B"]
        replayed = [b"Aa", b"Ab", b"Aa", b"Ab", b"Bc", b"Aa", b"Ab", b"Bc"], ["A", "B"]
        self.check(lambda printer: asyncio.run(retry_after_lost_reply(printer)), Printer,
                   ("lost Ab", recovered, recovered), (Reprint, ("lost Ab", duplicated, replayed)))

    def test_s4_async_failure_while_waiting_for_input(self):
        for close_error in (None, "close"):
            with self.subTest(close_error=close_error):
                self.check(lambda reader: asyncio.run(read_until_failure(reader, close_error)), Reader,
                           (["last"], "write", close_error, True),
                           (WaitForInput, (["last"], "stalled", close_error, True)))

    def test_s5_shared_lease_including_cancelled_part(self):
        def client(batch):
            lease = Lease()
            results = batch(lease, {"a", "b", "c"})
            results.finish("a", "red")
            results.heartbeat()
            results.finish("b", None)
            before_last = lease.events.copy()
            results.finish("c", "blue")
            return before_last, lease.events, lease.data

        data = ["red", "blue"]
        self.check(client, Batch, (["renew"], ["renew", "release"], data),
                   (ReleaseOnCancel, (["renew", "release"], ["renew", "release", "release"], data)),
                   (RenewPerPart, (["renew", "renew"], ["renew", "renew", "release"], data)))

    def test_s6_encoded_name_limit_including_suffix(self):
        def client(writer):
            output, rejected = [], []
            for name, number in [("ab", 9), ("ab", 10), ("abc", 10), ("éa", 9), ("éa", 10)]:
                try:
                    writer(output, name, number)
                except ValueError as error:
                    self.assertEqual(str(error), "name too long")
                    rejected.append((name, number))
                    continue
                self.assertEqual(output[-1].decode().split("#"), [name, str(number)])
            return output, rejected

        valid = [b"ab#9", b"ab#10", "éa#9".encode()]
        self.check(client, write_name, (valid, [("abc", 10), ("éa", 10)]),
                   (write_unchecked, ([b"ab#9", b"ab#10", b"abc#10", "éa#9".encode(), "éa#10".encode()], [])))

    def test_f1_external_samples_from_two_publishers(self):
        def client(reader):
            return [reader([version]).read(raw) for version, raw in SAMPLES]

        self.check(client, Catalog, [RED, BLUE], (SkipHeader, [BLUE, BLUE]))

    def test_f2_ambiguous_bytes_and_single_supported_mode(self):
        def client(reader):
            try:
                result = reader(["North/1", "South/2"]).read(b"\x01")
            except ValueError as error:
                result = str(error)
            return result, reader(["North/1"]).read(b"\x01")

        self.check(client, Catalog, ("ambiguous", RED), (GuessVersion, (RED, RED)))

    def test_f3_corruption_between_short_and_long_numbers(self):
        def client(reader):
            catalog = reader(["North/1"])
            first = catalog.read(b"\x01")
            try:
                error = catalog.read(b"\x81")
            except ValueError as exc:
                error = str(exc)
            last = catalog.read(b"\x81\x01")
            return first, error, last

        self.check(client, Catalog, (RED, "truncated", GREEN),
                   (FirstByte, (RED, RED, RED)), (CachedColor, (RED, "truncated", RED)))

    def test_t1_first_visit_after_statement(self):
        def client(pass_type):
            card = pass_type()
            fees = [card.visit() for _ in range(4)]
            card.tick()
            first = card.receive()
            fees.append(card.visit())
            card.tick()
            return fees, first, card.receive()

        fees = [0, 0, 1, 1, 1]
        self.check(client, Pass, (fees, (10, 2), (20, 1)),
                   (ResetAtStatement, ([0, 0, 1, 1, 0], (10, 2), (20, 0))),
                   (CarryCharges, (fees, (10, 2), (20, 3))))

    def test_t2_continuous_visits_and_empty_periods(self):
        def client(pass_type):
            card = pass_type()
            for _ in range(12):
                card.visit()
                card.tick()
            continuous = sum(card.receive()[1] for _ in range(12))
            card.tick()
            after_one = card.visit()
            card.tick()
            for _ in range(3):
                card.tick()
            after_three = card.visit()
            card.tick()
            return continuous, after_one, after_three, [card.receive()[1] for _ in range(6)]

        self.check(client, Pass, (10, 1, 0, [0, 1, 0, 0, 0, 0]),
                   (EarlyReset, (10, 0, 0, [0, 0, 0, 0, 0, 0])),
                   (NeverReset, (10, 1, 1, [0, 1, 0, 0, 0, 1])))

    def test_t3_boundary_precedes_visit_at_same_time(self):
        def client(pass_type):
            card = pass_type()
            card.visit()
            card.visit()
            fees = [card.visit(at=instant) for instant in (9, 10, 11)]
            card.advance_to(23)
            return fees, card.time, card.receive(), card.receive()

        self.check(client, Pass, ([1, 1, 1], 23, (10, 1), (20, 2)),
                   (LateStatement, ([1, 1, 1], 23, (23, 3), (23, 0))))

    def test_t4_two_routes_and_independent_pass(self):
        def client(pass_type):
            alice = pass_type()
            bob = pass_type()
            alice.visit()
            bob.visit()
            alice.tick()
            bob.tick()
            alice.scan()
            alice.visit()
            alice.tick()
            bob.tick()
            return [(card.receive()[1] + card.receive()[1], card.remaining) for card in (alice, bob)]

        self.check(client, Pass, [(1, 0), (0, 1)], (SeparateScanner, [(0, 0), (0, 1)]))


class DeliveryControls(unittest.TestCase):
    def test_slow_consumer_retains_each_change_with_bounded_pending_work(self):
        def send(offer):
            pending = []
            peak = 0
            for value in (2, 1, 4, 3, 5):
                offer(pending, value)
                peak = max(peak, len(pending))
            return peak, sum(pending)

        def merge_at_capacity(pending, value):
            if len(pending) == 2:
                pending[-1] += value
            else:
                pending.append(value)

        def discard_at_capacity(pending, value):
            if len(pending) < 2:
                pending.append(value)

        self.assertEqual(send(merge_at_capacity), (2, 15))
        self.assertEqual(send(list.append), (5, 15))
        self.assertEqual(send(discard_at_capacity), (2, 3))


# Printing. Each two-byte record is an order ID and a page ID. A new order
# or the end of input closes the preceding order. The receiver survives restarts.


class Receiver:
    def __init__(self):
        self.pages = []
        self.receipts = []
        self.held = asyncio.Queue()
        self.resume = asyncio.Event()
        self.hold = self.lose = None
        self.reject = False

    async def write(self, page):
        if page == self.hold:
            self.held.put_nowait(page)
            await self.resume.wait()
            if self.reject:
                raise OSError(f"rejected {page.decode()}")
        self.pages.append(page)
        if page == self.lose:
            raise OSError(f"lost {page.decode()}")


class Printer:
    def __init__(self, receiver):
        self.receiver = receiver

    async def save(self, page):
        if page not in self.receiver.pages:
            await self.receiver.write(page)

    def acknowledge(self, order):
        if order and order not in self.receiver.receipts:
            self.receiver.receipts.append(order)

    def start_order(self, previous):
        self.acknowledge(previous)

    async def print(self, chunks, final=True):
        order = None
        pending = b""
        for chunk in chunks:
            pending += chunk
            while len(pending) >= 2:
                page, pending = pending[:2], pending[2:]
                following = page[:1].decode()
                if order != following:
                    self.start_order(order)
                    order = following
                await self.save(page)
        if final:
            self.acknowledge(order)


class EarlyReceipt(Printer):
    async def save(self, page):
        if self.receiver.pages:
            self.acknowledge(page[:1].decode())
        await super().save(page)


class LateReceipt(Printer):
    def start_order(self, previous):
        self.previous = previous

    async def save(self, page):
        await super().save(page)
        self.acknowledge(self.previous)


class Reprint(Printer):
    async def save(self, page):
        await self.receiver.write(page)


async def print_with_hold(printer, chunks, page, saved=None, reject=False):
    receiver = Receiver()
    if saved:
        await printer(receiver).print([saved], final=False)
        assert not receiver.receipts
    receiver.hold = page
    receiver.reject = reject
    task = asyncio.create_task(printer(receiver).print(chunks))
    try:
        held = await asyncio.wait_for(receiver.held.get(), 2)
        assert held == page and not task.done()
        before = receiver.pages.copy(), receiver.receipts.copy()
    finally:
        receiver.resume.set()
    try:
        await asyncio.wait_for(task, 2)
    except OSError as error:
        failure = str(error)
    else:
        failure = None
    return before, (receiver.pages, receiver.receipts, failure)


async def retry_after_lost_reply(printer):
    receiver = Receiver()
    receiver.lose = b"Ab"
    try:
        await printer(receiver).print([b"AaAbBc"])
    except OSError as error:
        failure = str(error)
    else:
        raise AssertionError("reply was not lost")
    assert receiver.receipts == []
    receiver.lose = None
    await printer(receiver).print([b"AaAbBc"])
    recovered = receiver.pages.copy(), receiver.receipts.copy()
    await printer(receiver).print([b"AaAbBc"])
    return failure, recovered, (receiver.pages, receiver.receipts)


class Reader:
    def __init__(self, close_error):
        self.input = asyncio.Queue()
        self.reading = asyncio.Event()
        self.close_error = close_error
        self.closed = False
        self.cleanup = None
        self.pages = []

    def fail(self, error):
        self.error = error
        self.input.put_nowait(None)

    def close(self):
        self.closed = True
        if self.close_error:
            raise OSError(self.close_error)

    async def run(self):
        try:
            while True:
                self.reading.set()
                item = await self.input.get()
                if item is None:
                    raise self.error
                self.pages.append(item)
        finally:
            try:
                self.close()
            except OSError as error:
                self.cleanup = str(error)


class WaitForInput(Reader):
    def fail(self, error):
        self.error = error


async def read_until_failure(reader, close_error):
    service = reader(close_error)
    service.input.put_nowait("last")
    task = asyncio.create_task(service.run())
    await asyncio.wait_for(service.reading.wait(), 2)
    assert service.pages == ["last"] and service.input.empty() and not task.done()
    service.fail(OSError("write"))
    try:
        await asyncio.wait_for(task, 0.1)
    except TimeoutError:
        failure = "stalled"
    except OSError as error:
        failure = str(error)
    return service.pages, failure, service.cleanup, service.closed


# One heartbeat renews one lease. Cancellation counts as completion.
class Lease:
    def __init__(self):
        self.events = []
        self.data = []

    def renew(self):
        self.events.append("renew")

    def release(self):
        self.events.append("release")


class Batch:
    def __init__(self, lease, pending):
        self.lease = lease
        self.pending = pending

    def heartbeat(self):
        self.lease.renew()

    def finish(self, part, value):
        self.pending.remove(part)
        if value is not None:
            self.lease.data.append(value)
        if not self.pending:
            self.lease.release()


class ReleaseOnCancel(Batch):
    def finish(self, part, value):
        if value is None:
            self.lease.release()
        super().finish(part, value)


class RenewPerPart(Batch):
    def heartbeat(self):
        for _ in self.pending:
            self.lease.renew()


# The complete UTF-8 name, including the decimal suffix, must fit in five bytes.
def write_name(output, name, number):
    encoded = f"{name}#{number}".encode()
    if len(encoded) > 5:
        raise ValueError("name too long")
    output.append(encoded)


def write_unchecked(output, name, number):
    output.append(f"{name}#{number}".encode())


# Independent wire samples. Both editions have a header, red, blue and green
# at physical rows 0, 1, 2 and 129. North counts the header and South skips it.
# Both use unsigned LEB128. North sends 1 for red, South sends 1 for blue.
RED = ("red", "#ff0000")
BLUE = ("blue", "#0000ff")
GREEN = ("green", "#00ff00")
SAMPLES = [("North/1", b"\x01"), ("South/2", b"\x01")]


class Catalog:
    rows = {1: ("red", "#ff0000"), 2: ("blue", "#0000ff"), 129: ("green", "#00ff00")}
    offsets = {"North/1": 0, "South/2": 1}

    def __init__(self, versions):
        self.versions = versions

    def decode(self, raw):
        number = 0
        for position, byte in enumerate(raw):
            number |= (byte & 127) << (7 * position)
            if byte < 128:
                return number
        raise ValueError("truncated")

    def read(self, raw):
        if len(self.versions) != 1:
            raise ValueError("ambiguous")
        offset = self.offsets[self.versions[0]]
        return self.rows[self.decode(raw) + offset]


class SkipHeader(Catalog):
    offsets = {"North/1": 1, "South/2": 1}


class GuessVersion(Catalog):
    def __init__(self, versions):
        super().__init__(versions[:1])


class FirstByte(Catalog):
    def decode(self, raw):
        return raw[0] & 127


class CachedColor(Catalog):
    def read(self, raw):
        color = super().read(raw)
        if not hasattr(self, "cached"):
            self.cached = color
        return self.cached


# A tick closes a period before visits at that instant. Delivery can lag behind
# publication. A session ends after three consecutive, fully empty periods.
class Pass:
    empty_limit = 3

    def __init__(self):
        self.time = self.empty = self.charges = 0
        self.remaining = 2
        self.visited = False
        self.statements = []

    def visit(self, at=None):
        if at is not None:
            self.advance_to(at)
        self.visited = True
        if self.remaining:
            self.remaining -= 1
            return 0
        self.charges += 1
        return 1

    def scan(self):
        return self.visit()

    def advance_to(self, instant):
        while self.time // 10 < instant // 10:
            self.tick()
        self.time = instant

    def tick(self):
        self.time += 10 - self.time % 10
        self.empty = 0 if self.visited else self.empty + 1
        self.visited = False
        if self.empty == self.empty_limit:
            self.remaining = 2
        self.publish()

    def publish(self):
        self.statements.append((self.time, self.charges))
        self.charges = 0

    def receive(self):
        return self.statements.pop(0)


class ResetAtStatement(Pass):
    def publish(self):
        super().publish()
        self.remaining = 2


class CarryCharges(Pass):
    def publish(self):
        self.statements.append((self.time, self.charges))


class EarlyReset(Pass):
    empty_limit = 1


class NeverReset(Pass):
    empty_limit = None


class LateStatement(Pass):
    def publish(self):
        pass

    def receive(self):
        super().publish()
        return super().receive()


class SeparateScanner(Pass):
    def __init__(self):
        super().__init__()
        self.scanner = Pass()

    def scan(self):
        return self.scanner.visit()
