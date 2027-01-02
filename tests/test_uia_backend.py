"""The UI Automation backend, driven by a fake COM client.

No Windows machine and no `comtypes`: everything the backend calls goes through
`uia._connection`, so what these tests check is the conversation -- which
condition got built, which pattern was asked for, which property was read, what
happens when a provider refuses -- and never whether Windows obeys. That last
part is a list in docs/validation.md rather than something a fake can reach.

The fakes are shaped like the COM objects rather than like this backend's
methods: `FakeElement` answers `FindAll`/`GetCurrentPattern` the way
`IUIAutomationElement` does, `FakeAutomation` builds conditions the way
`IUIAutomation` does, and `_satisfies` evaluates those conditions the way a
provider would. What that buys is a test of the *two-layer* search: the
condition narrows the tree and the predicate decides the answer, and a test can
assert both halves separately.
"""

import re
import unittest
from unittest import mock

import pyguitest
from pyguitest.backends import uia
from pyguitest.capabilities import Capability
from pyguitest.errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    ElementNotActionable,
    ElementNotFound,
    PyGUITestError,
)


class ComFailure(Exception):
    """What a provider's refused HRESULT looks like from Python.

    Deliberately not `comtypes.COMError`: constructing one needs the COM error
    machinery, and what the backend does with it does not depend on which
    exception class it is. The one thing it *does* depend on is the signed
    `hresult` a real `COMError` carries -- `ComElementGone` below models the
    single value the backend reads; a bare `ComFailure` has none, which is
    every other refusal.
    """


class ComElementGone(ComFailure):
    """`UIA_E_ELEMENTNOTAVAILABLE`, the one refusal whose identity matters.

    Shaped like `comtypes.COMError` exactly as far as the backend reads it:
    the signed `hresult` attribute. It means the element the call was about no
    longer exists -- an answer, not a wedge -- which is why `_find` treats it
    differently from every other failure.
    """

    hresult = uia.UIA_E_ELEMENTNOTAVAILABLE


class _Interface:
    """One generated interface class, standing in for the real one.

    Its only job is to be a distinct object per name, so that a pattern fetched
    by one id and asked for another interface's class is refused here the way a
    real `QueryInterface` would refuse it.
    """

    def __init__(self, name):
        """Record the interface name this stands for."""
        self.name = name

    def __repr__(self):
        """The interface's own name, so a failure names the right one."""
        return self.name


class FakePoint:
    """A stand-in for the typelib's `POINT`, to check `_point` prefers it."""

    def __init__(self, x, y):
        """Carry the two coordinates, as the real structure's fields do."""
        self.x = x
        self.y = y


class FakePattern:
    """One control pattern: records its calls, answers its properties."""

    def __init__(self, **state):
        """Start with no calls recorded and whatever state a test passed."""
        self.calls = []
        self.state = state

    def Invoke(self):
        """The button's own "I have been pressed"."""
        self.calls.append("Invoke")

    def Toggle(self):
        """Flip a check box or switch."""
        self.calls.append("Toggle")

    def Select(self):
        """Select a list item, tab or menu entry."""
        self.calls.append("Select")
        self.state["selected"] = True

    def Expand(self):
        """Open a dropdown or tree item."""
        self.calls.append("Expand")
        self.state["expand_collapse_state"] = uia.ExpandCollapseState_Expanded

    def Collapse(self):
        """Close one."""
        self.calls.append("Collapse")
        self.state["expand_collapse_state"] = uia.ExpandCollapseState_Collapsed

    def ScrollIntoView(self):
        """Scroll an off-screen element into view."""
        self.calls.append("ScrollIntoView")

    def DoDefaultAction(self):
        """The MSAA default action, which is usually a click."""
        self.calls.append("DoDefaultAction")

    def SetValue(self, text):
        """Write a value into an editable field."""
        self.calls.append(("SetValue", text))

    def GetText(self, length):
        """Answer a text range's text, as `maxLength` allows."""
        self.calls.append(("GetText", length))
        return self.state.get("text")

    def fail(self, method):
        """Make `method` raise, the way a provider that refuses would."""

        def explode(*_args):
            raise ComFailure(f"0x80004005: {method} failed")

        setattr(self, method, explode)

    @property
    def CurrentToggleState(self):
        """`ToggleState_Off` unless a test said otherwise."""
        return self.state.get("toggle_state", uia.ToggleState_Off)

    @property
    def CurrentIsSelected(self):
        """False unless a test said otherwise."""
        return self.state.get("selected", False)

    @property
    def CurrentExpandCollapseState(self):
        """`ExpandCollapseState_LeafNode` unless a test said otherwise."""
        return self.state.get("expand_collapse_state", uia.ExpandCollapseState_LeafNode)

    @property
    def CurrentValue(self):
        """Whatever a test put there, or None."""
        return self.state.get("value")

    @property
    def DocumentRange(self):
        """The text range a Text pattern hands back."""
        return self.state.get("document")


class PatternHandle:
    """The `IUnknown` a pattern comes back as, before it is asked for a type."""

    def __init__(self, pattern, interface):
        """Carry the pattern object and the one interface it may be asked for."""
        self.pattern = pattern
        self.interface = interface

    def QueryInterface(self, interface):
        """The pattern, if the interface matches the pattern that was fetched."""
        if interface is not self.interface:
            raise ComFailure("0x80004002: E_NOINTERFACE")
        return self.pattern


class FakeArray:
    """`IUIAutomationElementArray`: a `Length` and an indexed `GetElement`."""

    def __init__(self, elements, gone=()):
        """Hold the elements, and the indices that will refuse to be read."""
        self.elements = elements
        self.gone = set(gone)

    @property
    def Length(self):
        """How many elements the search answered with."""
        return len(self.elements)

    def GetElement(self, index):
        """One element, or a failure where it closed before it could be read."""
        if index in self.gone:
            raise ComFailure("0x80040201: UIA_E_ELEMENTNOTAVAILABLE")
        return self.elements[index]


_PROPERTY_READERS = {
    uia.UIA_ControlTypePropertyId: ("CurrentControlType", None),
    uia.UIA_NamePropertyId: ("CurrentName", ""),
    uia.UIA_IsEnabledPropertyId: ("CurrentIsEnabled", True),
    uia.UIA_IsOffscreenPropertyId: ("CurrentIsOffscreen", False),
    uia.UIA_HelpTextPropertyId: ("CurrentHelpText", ""),
    uia.UIA_ClassNamePropertyId: ("CurrentClassName", ""),
}
"""Property id -> (the attribute a provider reads, what a refusal means).

Keyed by this module's own constants rather than by the numbers, so a
transcribed id and the attribute it stands for cannot drift apart here -- the
numbers themselves are pinned by `TestTheTranscribedIds`. The defaults are the
same ones the backend's own predicate uses, which is what keeps the two layers
of a search agreeing about a widget that answers only some questions.
"""


class FakeCondition:
    """One search condition, as a shape a test can assert against.

    Equal to another condition with the same shape, and to the shape itself, so
    a test can write the expected condition out in one expression:
    `("and", ("view",), ("property", 30003, 50000))`.
    """

    def __init__(self, shape):
        """Record the tuple this condition is, e.g. ("property", 30003, 50000)."""
        self.shape = shape

    def __eq__(self, other):
        """Whether `other` is this shape, or a condition that is."""
        if isinstance(other, FakeCondition):
            return self.shape == other.shape
        return self.shape == other

    def __repr__(self):
        """The shape, so a failing assertion prints something readable."""
        return f"Condition({self.shape!r})"


def _read(node, attribute, default):
    """One property, with the answer a provider that refuses it would give."""
    try:
        return getattr(node, attribute)
    except (AttributeError, ComFailure):
        return default


def _satisfies(node, condition):
    """Whether `node` satisfies `condition`, the way a provider would.

    Reads go through `_read`, so a property this fake does not implement is
    answered with the same default the backend's own predicate uses. The
    control-view condition selects everything here: these fakes carry no
    layout-only elements to filter out, so what it means is checked by asserting
    that a search is *combined* with it, not by the answers that come back.
    """
    shape = condition.shape
    if shape[0] in ("true", "view"):
        return True
    if shape[0] == "property":
        attribute, default = _PROPERTY_READERS[shape[1]]
        return _read(node, attribute, default) == shape[2]
    if shape[0] == "and":
        return _satisfies(node, shape[1]) and _satisfies(node, shape[2])
    if shape[0] == "or":
        return _satisfies(node, shape[1]) or _satisfies(node, shape[2])
    raise AssertionError(f"unknown condition {shape!r}")


class FakeElement:
    """One element of the fake tree, with the properties a test gives it.

    Properties are plain attributes, so `getattr` works on them exactly as it
    does on a comtypes pointer, and a test can leave one out entirely -- which
    is how the two-spelling hedge in `_current` is exercised: an element with
    neither `CurrentName` nor a `get_CurrentName()` is one a provider does not
    implement. `getters` holds the other spelling, `failure` makes every read
    raise, and `patterns` is what `GetCurrentPattern` answers from.
    """

    def __init__(self, automation, **properties):
        """Record this element's properties, and everything it has not got."""
        self.automation = automation
        self.children = []
        self.patterns = {}
        self.getters = {}
        self.finds = []
        self.focus_calls = 0
        self.pattern_calls = []
        self.failure = None
        self.find_failure = None
        self.focus_failure = None
        for name, value in properties.items():
            setattr(self, name, value)

    def __getattr__(self, name):
        """Answer the `get_Current*()` spelling, or refuse as a provider does.

        Only reached for names that are not attributes, which is exactly the
        case the backend's second spelling exists for.
        """
        failure = self.__dict__.get("failure")
        if failure is not None:
            raise failure
        getters = self.__dict__.get("getters", {})
        if name.startswith("get_") and name[4:] in getters:
            return getters[name[4:]]
        raise AttributeError(name)

    def add_pattern(self, key, pattern):
        """Publish control pattern `key` here, as a provider would.

        The interface class comes from the name in this module's own table, so a
        pattern fetched by one id and asked for another interface fails inside
        `QueryInterface` -- the one mistake a fake can catch here that a
        permissive provider would quietly survive.
        """
        pattern_id, interface_name = uia._PATTERN_INTERFACES[key]
        interface = getattr(self.automation.client, interface_name)
        self.patterns[pattern_id] = (pattern, interface)
        return pattern

    def GetCurrentPattern(self, pattern_id):
        """The pattern for `pattern_id`, or the failure a provider returns."""
        self.pattern_calls.append(pattern_id)
        if self.failure is not None:
            raise self.failure
        if pattern_id not in self.patterns:
            raise ComFailure(f"0x80004005: pattern {pattern_id} is not supported")
        pattern, interface = self.patterns[pattern_id]
        return PatternHandle(pattern, interface)

    def SetFocus(self):
        """Record a focus attempt, or fail the way a provider would."""
        self.focus_calls += 1
        if self.focus_failure is not None:
            raise self.focus_failure

    def FindAll(self, scope, condition):
        """Every element in `scope` whose properties satisfy `condition`."""
        self.finds.append((scope, condition))
        if self.find_failure is not None:
            raise self.find_failure
        if scope == uia.TreeScope_Children:
            candidates = list(self.children)
        else:
            candidates = list(self.descendants())
        return FakeArray(
            [child for child in candidates if _satisfies(child, condition)]
        )

    def descendants(self):
        """Every element below this one, depth first, this one excluded."""
        for child in self.children:
            yield child
            yield from child.descendants()


class NullPointer:
    """A NULL COM interface pointer: falsy, and emphatically not `None`.

    What COM actually answers where there is no object -- the root's parent,
    a pattern an element does not publish, a point over nothing. ctypes wraps
    address zero in an ordinary Python object and defines truthiness as
    "not NULL", so `if result is None` never fires for one.

    This exists because its absence hid a real bug: every fake here returned
    Python's `None`, so `_parent` at the root looked correct under test and
    returned a null-pointer-wrapping `Element('unknown', '')` against real UI
    Automation on Windows 11. A fake that cannot express the platform's own
    answer cannot test the code that handles it.
    """

    def __bool__(self):
        """False, the way a NULL ctypes pointer is."""
        return False

    def __repr__(self):
        """Recognisable in a failure message."""
        return "<NullPointer>"


class FakeWalker:
    """`IUIAutomationTreeWalker`, as far as `_parent` needs one."""

    def __init__(self, failure=None):
        """Start with no parents known and no failure configured."""
        self.parents = {}
        self.failure = failure

    def GetParentElement(self, node):
        """The parent a test recorded, or a NULL pointer at the root.

        A NULL pointer rather than None, because that is what COM answers --
        see `NullPointer`.
        """
        if self.failure is not None:
            raise self.failure
        return self.parents.get(node) or NullPointer()


class FakeAutomation:
    """`IUIAutomation`, as far as this backend calls it."""

    def __init__(self, client, root=None):
        """Hold the client module and the root every search starts from."""
        self.client = client
        self.walker = FakeWalker()
        self.root = root if root is not None else FakeElement(self)
        self.view = FakeCondition(("view",))
        self.created = []
        self.point_calls = []
        self.point_answer = None
        self.point_failure = None

    @property
    def ControlViewCondition(self):
        """The view condition every search is folded into."""
        return self.view

    @property
    def ControlViewWalker(self):
        """The walker `_parent` asks for a containing element."""
        return self.walker

    def GetRootElement(self):
        """The desktop element, which is this fake tree's root."""
        return self.root

    def CreatePropertyCondition(self, property_id, value):
        """One property condition, recorded so a test can assert the id."""
        return self._record(FakeCondition(("property", property_id, value)))

    def CreateAndCondition(self, first, second):
        """Two conditions requiring both, folded pairwise by the backend."""
        return self._record(FakeCondition(("and", first, second)))

    def CreateOrCondition(self, first, second):
        """Two conditions requiring either."""
        return self._record(FakeCondition(("or", first, second)))

    def CreateTrueCondition(self):
        """The match-everything condition."""
        return self._record(FakeCondition(("true",)))

    def ElementFromPoint(self, point):
        """Record the point and answer with whatever a test put there."""
        self.point_calls.append(point)
        if self.point_failure is not None:
            raise self.point_failure
        return self.point_answer

    def CompareElements(self, first, second):
        """Identity, which is what the real call answers about two pointers."""
        return first is second

    def _record(self, condition):
        """Note a condition as built, and hand it back."""
        self.created.append(condition)
        return condition


class FakeClient:
    """The generated `UIAutomationClient` module, as this backend uses it.

    Any `IUIAutomation*` name the module asks for comes back as its own
    sentinel, so the pattern interfaces need no maintenance here. Anything else
    -- `POINT`, say -- is genuinely absent unless a test puts one in, which is
    how `_point`'s fallback branch is reached.
    """

    def __init__(self, point=None):
        """Optionally carry a typelib `POINT` class for the point test."""
        self.interfaces = {}
        if point is not None:
            self.POINT = point

    def __getattr__(self, name):
        """One sentinel per `IUIAutomation*` interface name; others are absent."""
        if not name.startswith("IUIAutomation"):
            raise AttributeError(name)
        interfaces = self.__dict__.setdefault("interfaces", {})
        return interfaces.setdefault(name, _Interface(name))


class FakeComtypes:
    """`comtypes.client`, recording the module load and the object creation."""

    def __init__(self, module=None, load_failure=None, create_failure=None):
        """Configure what `GetModule` and `CreateObject` should answer."""
        self.module = FakeClient() if module is None else module
        self.load_failure = load_failure
        self.create_failure = create_failure
        self.modules = []
        self.created = []

    def GetModule(self, name):
        """The generated bindings, or the failure a broken typelib gives."""
        self.modules.append(name)
        if self.load_failure is not None:
            raise self.load_failure
        return self.module

    def CreateObject(self, clsid, interface=None):
        """The automation object, or the failure a refused CLSID gives."""
        self.created.append((clsid, interface))
        if self.create_failure is not None:
            raise self.create_failure
        return "the automation object"


class UiaTestCase(unittest.TestCase):
    """A backend wired to a fake COM client, and the helpers to build a tree."""

    real_connection = staticmethod(uia._connection)
    """The module's own `_connection`, captured before `setUp` replaces it.

    `TestAvailability` is a test *of* that function, so it has to call the real
    one while the seam is patched for everything else.
    """

    def setUp(self):
        """Wire the seam to the fakes, then build a backend through it."""
        self.client = FakeClient()
        self.automation = FakeAutomation(self.client)
        patcher = mock.patch.object(uia, "_connection", self._connection)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The type-library cache is module-level state, and it has to start
        # *empty* rather than at whatever it happens to hold: a fake left in it
        # by the test before is one leak, but so is a real
        # `UIAutomationClient` module loaded earlier in the process by a test
        # that composed a live Windows session. `client_module()` answers from
        # the cache without asking `comtypes_client()`, so `TestAvailability`
        # would be reading the cache rather than the seam it is a test of.
        cache = mock.patch.object(uia, "_CLIENT_MODULE", None)
        cache.start()
        self.addCleanup(cache.stop)
        self.backend = uia.UiaBackend()

    def _connection(self):
        """The fake pair `uia._connection` answers with for this test."""
        return self.client, self.automation

    def node(self, control_type=50000, name="", **fields):
        """One element of the fake tree, with the properties a test cares about.

        The defaults make it an enabled, on-screen button with no name, so a
        test spells out only the parts it is about.
        """
        defaults = {
            "CurrentControlType": control_type,
            "CurrentName": name,
            "CurrentIsEnabled": True,
            "CurrentIsOffscreen": False,
            "CurrentHelpText": "",
        }
        defaults.update(fields)
        return FakeElement(self.automation, **defaults)

    def add(self, parent, **properties):
        """One more element under `parent`, which the walker knows about too."""
        child = self.node(**properties)
        parent.children.append(child)
        self.automation.walker.parents[child] = parent
        return child

    def element(self, node, session=None):
        """The wrapper a caller would be handed for `node`."""
        return uia.Element(node, self.backend, session)


class TestAvailability(UiaTestCase):
    """What decides whether a Windows session can have elements at all."""

    def test_available_is_false_where_comtypes_is_missing(self):
        with mock.patch.object(uia, "comtypes_client", lambda: None):
            self.assertFalse(uia.available())

    def test_available_follows_the_type_library_load(self):
        comtypes = FakeComtypes()
        with mock.patch.object(uia, "comtypes_client", lambda: comtypes):
            self.assertTrue(uia.available())
        self.assertEqual(comtypes.modules, ["UIAutomationCore.dll"])

    def test_a_successful_load_is_cached(self):
        comtypes = FakeComtypes()
        with mock.patch.object(uia, "comtypes_client", lambda: comtypes):
            uia.client_module()
            uia.client_module()
        self.assertEqual(len(comtypes.modules), 1)

    def test_a_failed_load_is_not_cached(self):
        # A box that had no UIAutomationCore.dll and has since installed one
        # must be able to answer yes without restarting the process.
        comtypes = FakeComtypes(load_failure=OSError("no typelib"))
        with mock.patch.object(uia, "comtypes_client", lambda: comtypes):
            self.assertIsNone(uia.client_module())
            comtypes.load_failure = None
            self.assertIsNotNone(uia.client_module())

    def test_the_connection_names_the_extra_when_there_is_no_uia(self):
        with mock.patch.object(uia, "comtypes_client", lambda: None):
            with self.assertRaises(BackendUnavailable) as caught:
                self.real_connection()
        self.assertIn("pyguitest[windows]", str(caught.exception))

    def test_the_connection_asks_for_the_documented_clsid_and_interface(self):
        comtypes = FakeComtypes()
        with mock.patch.object(uia, "comtypes_client", lambda: comtypes):
            client, automation = self.real_connection()
        [(clsid, interface)] = comtypes.created
        self.assertEqual(clsid, "{ff48dba4-60ef-4201-aa87-54103eef594e}")
        self.assertIs(interface, client.IUIAutomation)
        self.assertEqual(automation, "the automation object")

    def test_a_refused_create_object_is_a_typed_error(self):
        comtypes = FakeComtypes(create_failure=ComFailure("0x80040154"))
        with mock.patch.object(uia, "comtypes_client", lambda: comtypes):
            with self.assertRaises(BackendUnavailable) as caught:
                self.real_connection()
        self.assertIn("0x80040154", str(caught.exception))

    def test_the_backend_refuses_to_build_without_uia(self):
        def refuse():
            raise BackendUnavailable("no comtypes, no elements")

        with mock.patch.object(uia, "_connection", refuse):
            with self.assertRaises(BackendUnavailable):
                uia.UiaBackend()

    def test_the_thread_is_put_in_an_apartment_before_the_object_is_created(self):
        # COM is per thread and comtypes only initializes the one that imported
        # it, so a Session built on any other thread would reach CreateObject
        # with no apartment and have "CoInitialize has not been called"
        # reported as this machine having no UI Automation at all.
        order = []
        comtypes = FakeComtypes()
        create = comtypes.CreateObject

        def record_create(clsid, interface=None):
            order.append("create")
            return create(clsid, interface=interface)

        comtypes.CreateObject = record_create
        with mock.patch.object(uia, "comtypes_client", lambda: comtypes):
            with mock.patch.object(
                uia, "_initialize_com", lambda: order.append("coinit")
            ):
                self.real_connection()
        self.assertEqual(order, ["coinit", "create"])

    def test_initializing_com_is_silent_where_there_is_no_comtypes(self):
        # Every failure belongs to CreateObject one line later, which reports
        # it with a reason; this call only ever prepares the thread.
        self.assertIsNone(uia._initialize_com())


class TestTheTranscribedIds(unittest.TestCase):
    """The numbers this module transcribes.

    No fake can check these -- they are what a provider on the other side
    compares against -- so they are pinned here against the documentation, and
    docs/validation.md carries the first run that confirms them live. A change
    here is a claim about the SDK, and should be made with uiautomationclient.h
    open.
    """

    def test_the_property_ids_are_the_documented_ones(self):
        self.assertEqual(uia.UIA_BoundingRectanglePropertyId, 30001)
        self.assertEqual(uia.UIA_ProcessIdPropertyId, 30002)
        self.assertEqual(uia.UIA_ControlTypePropertyId, 30003)
        self.assertEqual(uia.UIA_NamePropertyId, 30005)
        self.assertEqual(uia.UIA_IsEnabledPropertyId, 30010)
        self.assertEqual(uia.UIA_HelpTextPropertyId, 30013)
        self.assertEqual(uia.UIA_IsOffscreenPropertyId, 30022)

    def test_the_pattern_ids_are_the_documented_ones(self):
        self.assertEqual(uia.UIA_InvokePatternId, 10000)
        self.assertEqual(uia.UIA_ValuePatternId, 10002)
        self.assertEqual(uia.UIA_RangeValuePatternId, 10003)
        self.assertEqual(uia.UIA_ExpandCollapsePatternId, 10005)
        self.assertEqual(uia.UIA_SelectionItemPatternId, 10010)
        self.assertEqual(uia.UIA_TextPatternId, 10014)
        self.assertEqual(uia.UIA_TogglePatternId, 10015)
        self.assertEqual(uia.UIA_ScrollItemPatternId, 10017)
        self.assertEqual(uia.UIA_LegacyIAccessiblePatternId, 10018)

    def test_the_tree_scopes_and_toggle_states_are_the_documented_ones(self):
        self.assertEqual(uia.TreeScope_Children, 2)
        self.assertEqual(uia.TreeScope_Descendants, 4)
        self.assertEqual(
            (uia.ToggleState_Off, uia.ToggleState_On, uia.ToggleState_Indeterminate),
            (0, 1, 2),
        )

    def test_the_element_gone_hresult_is_the_documented_one(self):
        # 0x80040201 as the signed 32-bit value comtypes carries on a COMError.
        self.assertEqual(uia.UIA_E_ELEMENTNOTAVAILABLE, -2147220991)
        self.assertEqual(uia.UIA_E_ELEMENTNOTAVAILABLE & 0xFFFFFFFF, 0x80040201)

    def test_every_pattern_names_an_interface_the_client_module_has(self):
        client = FakeClient()
        for key, (_pattern_id, interface_name) in uia._PATTERN_INTERFACES.items():
            with self.subTest(pattern=key):
                self.assertIsNotNone(getattr(client, interface_name))

    def test_every_action_names_a_pattern_and_a_method(self):
        for action, (key, method) in uia._ACTIONS.items():
            with self.subTest(action=action):
                self.assertIn(key, uia._PATTERN_INTERFACES)
                self.assertIsInstance(method, str)
                self.assertTrue(method)


class TestTheCapabilitySet(UiaTestCase):
    """What this backend claims, which is one half of Windows support."""

    def test_the_element_capabilities_are_claimed(self):
        for capability in (
            Capability.ELEMENT_TREE,
            Capability.ELEMENT_ACTION,
            Capability.ELEMENT_GEOMETRY,
        ):
            with self.subTest(capability=capability):
                self.assertIn(capability, self.backend.capabilities)

    def test_no_window_capability_is_claimed(self):
        # The ADR's split, and structural rather than cautious: the objects this
        # backend hands back are elements, so a placement or state call granted
        # here would have no window handle to act on.
        claimed = [
            capability.name
            for capability in self.backend.capabilities
            if capability.name.startswith("WINDOW_")
        ]
        self.assertEqual(claimed, [])

    def test_no_input_capability_is_claimed(self):
        for capability in (
            Capability.POINTER_MOVE,
            Capability.POINTER_BUTTON,
            Capability.POINTER_SCROLL,
            Capability.KEY_EVENT,
            Capability.TEXT_ENTRY,
            Capability.INPUT_SYNC,
        ):
            with self.subTest(capability=capability):
                self.assertNotIn(capability, self.backend.capabilities)

    def test_the_dpi_context_is_set_when_the_backend_is_built(self):
        # UIA answers in physical pixels, so a thread that has not said which
        # it is would be reading a virtualised desktop instead.
        calls = []
        with mock.patch.object(
            uia._winapi, "set_thread_dpi_awareness", lambda: calls.append(1)
        ):
            uia.UiaBackend()
        self.assertEqual(calls, [1])

    def test_a_search_after_close_refuses_and_says_which_backend(self):
        self.backend.close()
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.find_elements(role="push button")
        self.assertIn("closed", str(caught.exception))
        self.assertEqual(caught.exception.backend, "uia")

    def test_a_hit_test_after_close_refuses_rather_than_answering_none(self):
        # close() documents that every search *and hit test* goes back through
        # the automation object and refuses through `_uia`, naming what
        # happened. Swallowing that typed refusal into None said "nothing is
        # at that point" about a backend that was not asked at all.
        self.backend.close()
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.element_at(10, 10)
        self.assertIn("closed", str(caught.exception))
        self.assertEqual(caught.exception.backend, "uia")

    def test_an_element_the_caller_holds_still_answers_after_close(self):
        # The pointers are the caller's own; only the automation object is gone.
        node = self.node(name="Save")
        element = self.element(node)
        self.backend.close()
        self.assertEqual(element.name, "Save")


class TestTheDesktopElementIsAskedForSafely(UiaTestCase):
    """GetRootElement is a cross-process call, and fails like the others.

    Every other COM call in the backend translates a provider failure into a
    typed refusal. This one did not, so an RPC failure to an out-of-process
    provider -- or a session-state transition -- came out of `root_element()`
    and `find_elements()` as a raw COMError that no documented `except`
    catches.
    """

    def _make_it_fail(self):
        """A desktop element the UIA core refuses to hand back."""

        def refuse():
            raise OSError(
                "-2147220991: an event was unable to invoke any of the subscribers"
            )

        self.automation.GetRootElement = refuse

    def test_root_element_translates_a_refusal(self):
        self._make_it_fail()
        with self.assertRaises(CapabilityUnsupported) as ctx:
            self.backend.root_element()
        self.assertIn("desktop element", str(ctx.exception))

    def test_an_unscoped_search_translates_the_same_refusal(self):
        self._make_it_fail()
        with self.assertRaises(CapabilityUnsupported):
            self.backend.find_elements(name="Save")

    def test_a_scoped_search_never_asks_for_the_root_at_all(self):
        # `within=` supplies its own node, so a desktop element the core will
        # not hand back must not break a search that never needed it.
        self._make_it_fail()
        scope = self.node(name="Dialog")
        self.add(scope, name="Save")
        found = self.backend.find_elements(name="Save", within=self.element(scope))
        self.assertEqual([element.name for element in found], ["Save"])


class TestFindingElements(UiaTestCase):
    """The search, which is asked twice: once of UIA, once of the predicate."""

    def property_conditions(self):
        """The (id, value) pairs among the conditions built so far."""
        return [
            condition.shape[1:]
            for condition in self.automation.created
            if condition.shape[0] == "property"
        ]

    def condition_kinds(self):
        """The kind of every condition built so far, e.g. ["property", "or"]."""
        return [condition.shape[0] for condition in self.automation.created]

    def searched_condition(self):
        """The one condition the last search handed to `FindAll`."""
        _scope, condition = self.automation.root.finds[-1]
        return condition

    def test_a_role_is_pushed_down_as_a_control_type_condition(self):
        self.automation.root.children.append(self.node(control_type=50000, name="OK"))
        found = self.backend.find_elements(role="push button")
        self.assertEqual([element.name for element in found], ["OK"])
        self.assertIn(
            (uia.UIA_ControlTypePropertyId, 50000), self.property_conditions()
        )

    def test_a_role_that_spans_two_control_types_becomes_an_or(self):
        # `push button` covers Button and SplitButton, `panel` covers Pane and
        # Group; anything else would find only half of what a caller asked for.
        self.automation.root.children.append(
            self.node(control_type=50033, name="Group")
        )
        found = self.backend.find_elements(role="panel")
        self.assertEqual([element.name for element in found], ["Group"])
        self.assertIn(
            (uia.UIA_ControlTypePropertyId, 50026), self.property_conditions()
        )
        self.assertIn(
            (uia.UIA_ControlTypePropertyId, 50033), self.property_conditions()
        )
        self.assertIn("or", self.condition_kinds())

    def test_role_accepts_several_roles_at_once(self):
        # role=(...) matches any of them in one search -- see
        # roles.spellings, which both the pushed-down condition and the
        # client-side predicate resolve through.
        self.automation.root.children.append(self.node(control_type=50000, name="OK"))
        self.automation.root.children.append(
            self.node(control_type=50002, name="Enable notifications")
        )
        found = self.backend.find_elements(role=("push button", "check box"))
        self.assertEqual(
            {element.name for element in found}, {"OK", "Enable notifications"}
        )
        self.assertIn(
            (uia.UIA_ControlTypePropertyId, 50000), self.property_conditions()
        )
        self.assertIn(
            (uia.UIA_ControlTypePropertyId, 50002), self.property_conditions()
        )

    def test_a_name_is_pushed_down_as_a_property_condition(self):
        self.automation.root.children.append(self.node(name="Save"))
        self.backend.find_elements(name="Save")
        self.assertIn((uia.UIA_NamePropertyId, "Save"), self.property_conditions())

    def test_an_enabled_filter_is_pushed_down(self):
        self.backend.find_elements(enabled=False)
        self.assertIn((uia.UIA_IsEnabledPropertyId, False), self.property_conditions())

    def test_a_visible_filter_asks_the_inverse_property(self):
        # The property is IsOffscreen: asking for visible elements is asking UIA
        # for the ones that are not offscreen.
        for visible, offscreen in ((True, False), (False, True)):
            with self.subTest(visible=visible):
                self.automation.created.clear()
                self.backend.find_elements(visible=visible)
                self.assertIn(
                    (uia.UIA_IsOffscreenPropertyId, offscreen),
                    self.property_conditions(),
                )

    def test_a_description_is_pushed_down_as_help_text(self):
        self.backend.find_elements(description="Saves the file")
        self.assertIn(
            (uia.UIA_HelpTextPropertyId, "Saves the file"), self.property_conditions()
        )

    def test_a_whole_search_is_combined_with_the_control_view(self):
        self.backend.find_elements(role="check box")
        self.assertEqual(
            self.searched_condition().shape,
            ("and", ("view",), ("property", uia.UIA_ControlTypePropertyId, 50002)),
        )

    def test_several_filters_are_folded_pairwise(self):
        # No array of conditions is built: `CreateAndCondition` takes two, and
        # the three-or-more form wants pointers a Python caller cannot pass.
        self.backend.find_elements(role="push button", name="OK", enabled=True)
        outer = self.searched_condition()
        self.assertEqual(outer.shape[0], "and")
        self.assertEqual(
            outer.shape[2].shape, ("property", uia.UIA_IsEnabledPropertyId, True)
        )
        inner = outer.shape[1]
        self.assertEqual(inner.shape[0], "and")
        self.assertEqual(
            inner.shape[2].shape, ("property", uia.UIA_NamePropertyId, "OK")
        )
        both = inner.shape[1]
        self.assertEqual(both.shape[0], "and")
        self.assertIs(both.shape[1], self.automation.view)
        # `push button` is two control types, so the role filter is an or --
        # the deepest fold here, and still two conditions at a time.
        self.assertEqual(
            both.shape[2],
            (
                "or",
                ("property", uia.UIA_ControlTypePropertyId, 50000),
                ("property", uia.UIA_ControlTypePropertyId, 50031),
            ),
        )

    def test_the_scope_is_descendants_and_starts_at_the_root(self):
        self.backend.find_elements(role="push button")
        scope, _condition = self.automation.root.finds[-1]
        self.assertEqual(scope, uia.TreeScope_Descendants)

    def test_a_within_element_is_where_the_search_starts(self):
        parent = self.node()
        self.add(parent, name="Inside")
        found = self.backend.find_elements(within=self.element(parent), name="Inside")
        self.assertEqual([element.name for element in found], ["Inside"])
        self.assertEqual(self.automation.root.finds, [])
        self.assertEqual(len(parent.finds), 1)
        self.assertEqual(parent.finds[0][0], uia.TreeScope_Descendants)

    def test_a_regex_name_is_not_pushed_down_and_still_matches(self):
        # A regex cannot be a property condition, so the search is unnarrowed
        # and the predicate is what picks the answer out.
        self.automation.root.children.append(self.node(name="Save As"))
        self.automation.root.children.append(self.node(name="Delete"))
        found = self.backend.find_elements(name=re.compile("^Save"))
        self.assertEqual([element.name for element in found], ["Save As"])
        self.assertEqual(self.property_conditions(), [])

    def test_a_predicate_is_applied_after_the_search(self):
        self.automation.root.children.append(self.node(name="Delete"))
        self.automation.root.children.append(self.node(name="Keep"))
        found = self.backend.find_elements(
            predicate=lambda element: element.name == "Delete"
        )
        self.assertEqual([element.name for element in found], ["Delete"])

    def test_a_role_uia_cannot_report_finds_nothing_and_says_so(self):
        # `switch` has no UIA control type at all -- a search for it narrows
        # to nothing (no property condition) and the predicate rejects every
        # candidate, the honest "there is none here".
        self.automation.root.children.append(self.node(control_type=50002, name="Hi"))
        self.assertEqual(self.backend.find_elements(role="switch"), [])
        self.assertEqual(self.property_conditions(), [])

    def test_find_element_is_the_first_match(self):
        for name in ("One", "Two"):
            self.automation.root.children.append(self.node(name=name))
        self.assertEqual(self.backend.find_element(name="Two").name, "Two")

    def test_find_element_is_none_when_nothing_matches(self):
        self.assertIsNone(self.backend.find_element(name="Nowhere"))

    def test_an_empty_result_is_an_empty_list_rather_than_an_error(self):
        # "Nothing matched" is an answer; only a refused search raises, which is
        # the distinction the next test is about.
        self.assertEqual(self.backend.find_elements(role="push button"), [])

    def test_a_search_that_is_refused_is_a_typed_error(self):
        self.automation.root.find_failure = ComFailure("0x80004005: provider gone")
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.find_elements(role="push button")
        self.assertIn("could not search", str(caught.exception))

    def test_a_search_in_a_container_that_closed_is_empty_not_refused(self):
        # UIA_E_ELEMENTNOTAVAILABLE from FindAll means the `within=` container
        # itself is gone -- its window closed -- and a dead container contains
        # nothing, which is an answer rather than a backend that cannot
        # search. Reported as CapabilityUnsupported it *would* make "is it
        # gone yet?" raise at exactly the moment it was waiting for.
        #
        # Latent rather than observed: measured on Windows 10 19045 a dead
        # container answers S_OK with an empty or NULL array instead, across
        # five dialog/window/frame combinations, so the HRESULT is what UIA
        # documents rather than what that build produces. Hence the injected
        # fault here -- which is the only way to reach the branch at all.
        scope = self.node(name="Dialog")
        scope.find_failure = ComElementGone("0x80040201: UIA_E_ELEMENTNOTAVAILABLE")
        found = self.backend.find_elements(name="Save", within=self.element(scope))
        self.assertEqual(found, [])

    def test_a_wait_until_gone_shaped_poll_completes_when_the_dialog_closes(self):
        # The flow Session._poll_until runs unguarded: poll a search scoped to
        # the dialog until it answers empty. The dialog closing between polls
        # is the event being waited for, so the poll after it has to answer
        # "nothing there" rather than raise.
        dialog = self.node(name="Dialog")
        self.add(dialog, name="Save")
        scope = self.element(dialog)
        before = self.backend.find_elements(name="Save", within=scope)
        self.assertEqual([found.name for found in before], ["Save"])
        dialog.find_failure = ComElementGone("0x80040201: UIA_E_ELEMENTNOTAVAILABLE")
        self.assertEqual(self.backend.find_elements(name="Save", within=scope), [])

    def test_an_element_that_vanishes_mid_walk_is_skipped(self):
        first, second = self.node(name="One"), self.node(name="Two")
        self.automation.root.FindAll = lambda _scope, _condition: FakeArray(
            [first, second], gone={0}
        )
        found = self.backend.find_elements()
        self.assertEqual([element.name for element in found], ["Two"])

    def test_a_widget_that_answers_half_the_questions_is_not_filtered_out(self):
        # A provider that does not implement IsEnabled has not said "disabled",
        # and both layers of the search take it as enabled -- the narrowing here
        # and the predicate after it.
        node = FakeElement(self.automation, CurrentControlType=50000)
        self.automation.root.children.append(node)
        found = self.backend.find_elements(enabled=True)
        self.assertEqual(len(found), 1)

    def test_a_read_that_a_provider_refuses_falls_back_to_a_safe_answer(self):
        # Every read raises: a stale pointer, or a provider that has stopped.
        node = FakeElement(self.automation, failure=ComFailure("0x80040201"))
        element = self.element(node)
        self.assertEqual(element.name, "")
        self.assertTrue(element.enabled)
        self.assertTrue(element.visible)
        self.assertFalse(element.alive)
        self.assertEqual(element.role, "unknown")


class TestElementState(UiaTestCase):
    """The reads, including the two spellings `_current` exists for."""

    def test_the_name_comes_from_the_element(self):
        self.assertEqual(self.element(self.node(name="Save")).name, "Save")

    def test_a_name_that_is_not_there_reads_as_empty(self):
        node = FakeElement(self.automation, CurrentControlType=50000)
        self.assertEqual(self.element(node).name, "")

    def test_the_getter_spelling_answers_when_there_is_no_attribute(self):
        # comtypes may bind a [propget] as an attribute or as `get_X()`; this
        # is the second, and which one it is cannot be settled from a document.
        node = FakeElement(self.automation, CurrentControlType=50000)
        node.getters["CurrentName"] = lambda: "Save"
        self.assertEqual(self.element(node).name, "Save")

    def test_a_current_member_bound_as_a_method_that_refuses_is_the_default(self):
        # The third shape a comtypes build can take: the Current* member bound
        # as a bound METHOD, so `getattr` succeeds without calling COM and the
        # trailing call is the cross-process one. A stale element refuses
        # *that* call, and it raised raw out of `Element.alive` and a search's
        # predicate -- exactly the instability `_current`'s hedge documents --
        # where the get_ spelling's call was already guarded.
        def stale():
            raise ComFailure("0x80040201: this element's provider has gone")

        node = FakeElement(self.automation, CurrentControlType=stale, CurrentName=stale)
        element = self.element(node)
        self.assertEqual(element.name, "")
        self.assertFalse(element.alive)

    def test_the_role_is_translated_from_the_control_type(self):
        self.assertEqual(
            self.element(self.node(control_type=50000)).role, "push button"
        )
        self.assertEqual(self.element(self.node(control_type=50010)).role, "menu bar")

    def test_a_control_type_outside_the_table_is_unknown(self):
        self.assertEqual(self.element(self.node(control_type=50999)).role, "unknown")
        self.assertEqual(self.element(self.node(control_type=None)).role, "unknown")

    def test_enabled_and_visible_are_booleans(self):
        self.assertFalse(self.element(self.node(CurrentIsEnabled=False)).enabled)
        self.assertFalse(self.element(self.node(CurrentIsOffscreen=True)).visible)

    def test_the_description_is_the_help_text(self):
        node = self.node(CurrentHelpText="Saves the current file")
        self.assertEqual(self.element(node).description, "Saves the current file")

    def test_text_prefers_the_text_pattern(self):
        node = self.node()
        pattern = node.add_pattern("text", FakePattern())
        pattern.state["document"] = FakePattern(text="the whole paragraph")
        self.assertEqual(self.element(node).text, "the whole paragraph")

    def test_text_falls_back_to_the_value_pattern(self):
        node = self.node()
        node.add_pattern("value", FakePattern(value="typed text"))
        self.assertEqual(self.element(node).text, "typed text")

    def test_an_element_with_neither_pattern_has_no_text(self):
        self.assertIsNone(self.element(self.node()).text)

    def test_value_comes_from_the_range_value_pattern(self):
        node = self.node()
        node.add_pattern("range value", FakePattern(value=42))
        self.assertEqual(self.element(node).value, 42.0)

    def test_a_value_that_is_not_a_number_is_none(self):
        node = self.node()
        node.add_pattern("range value", FakePattern(value="not a number"))
        self.assertIsNone(self.element(node).value)

    def test_an_element_without_a_range_value_pattern_has_no_value(self):
        self.assertIsNone(self.element(self.node()).value)

    def test_checked_follows_the_toggle_state(self):
        for state, expected in (
            (uia.ToggleState_On, True),
            (uia.ToggleState_Off, False),
            # A mixed-state check box has not said "set" or "not set", and True
            # would be a claim about the widget rather than about its answer.
            (uia.ToggleState_Indeterminate, None),
        ):
            with self.subTest(state=state):
                node = self.node()
                node.add_pattern("toggle", FakePattern(toggle_state=state))
                element = self.element(node)
                self.assertEqual(element.checked, expected)
                self.assertTrue(element.checkable)

    def test_an_element_without_a_toggle_pattern_is_not_checkable(self):
        element = self.element(self.node())
        self.assertIsNone(element.checked)
        self.assertFalse(element.checkable)

    def test_a_radio_buttons_checked_is_its_selection(self):
        # UI Automation publishes a radio button as a SelectionItem, not a
        # Toggle; reporting None for a selected one made expect_checked fail on
        # Windows where AT-SPI and macOS report the same button checked.
        for selected in (True, False):
            with self.subTest(selected=selected):
                node = self.node(control_type=50013)  # RadioButton
                node.add_pattern("selection item", FakePattern(selected=selected))
                element = self.element(node)
                self.assertIs(element.checked, selected)
                self.assertTrue(element.checkable)

    def test_a_selectable_non_radio_is_still_not_checkable(self):
        node = self.node(control_type=50007)  # ListItem
        node.add_pattern("selection item", FakePattern(selected=True))
        element = self.element(node)
        self.assertIsNone(element.checked)
        self.assertFalse(element.checkable)

    def test_selected_follows_the_selection_item_pattern(self):
        node = self.node()
        node.add_pattern("selection item", FakePattern(selected=True))
        element = self.element(node)
        self.assertTrue(element.selected)
        self.assertTrue(element.selectable)

    def test_an_element_that_cannot_be_selected_has_no_selection(self):
        element = self.element(self.node())
        self.assertIsNone(element.selected)
        self.assertFalse(element.selectable)

    def test_expanded_follows_the_expand_collapse_state(self):
        for state, expected in (
            (uia.ExpandCollapseState_Expanded, True),
            (uia.ExpandCollapseState_Collapsed, False),
            # A tree view showing some but not all of a node's children --
            # read as expanded, the way a real user would describe it.
            (uia.ExpandCollapseState_PartiallyExpanded, True),
        ):
            with self.subTest(state=state):
                node = self.node()
                node.add_pattern(
                    "expand collapse", FakePattern(expand_collapse_state=state)
                )
                element = self.element(node)
                self.assertEqual(element.expanded, expected)
                self.assertTrue(element.expandable)

    def test_a_leaf_node_is_not_expandable(self):
        # LeafNode is what a provider answers for "nothing to expand", not a
        # closed disclosure control -- the same None `checked` gives an
        # element with no Toggle pattern at all.
        node = self.node()
        node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_LeafNode),
        )
        element = self.element(node)
        self.assertIsNone(element.expanded)
        self.assertFalse(element.expandable)

    def test_an_element_without_an_expand_collapse_pattern_is_not_expandable(self):
        element = self.element(self.node())
        self.assertIsNone(element.expanded)
        self.assertFalse(element.expandable)

    def test_focus_is_read_from_the_element(self):
        self.assertTrue(self.element(self.node(CurrentHasKeyboardFocus=True)).focused)
        self.assertFalse(self.element(self.node()).focused)

    def test_actions_are_the_patterns_that_are_actually_there(self):
        node = self.node()
        node.add_pattern("invoke", FakePattern())
        node.add_pattern("toggle", FakePattern())
        self.assertEqual(self.element(node).actions, ["invoke", "toggle"])
        self.assertEqual(self.element(self.node()).actions, [])

    def test_a_pattern_lookup_is_not_repeated_on_the_same_element(self):
        # `expandable` and `expanded` both ask "does this element publish
        # expand collapse" -- that used to be two separate GetCurrentPattern
        # calls for the identical question, and pyguitest-recorder's
        # ElementRef reads several such pairs off one Element per click
        # (actions checks all seven patterns; expanded/selectable each
        # check one of those seven again). Measured live as part of a real
        # click's total round-trip time, which a native double-click's own
        # synchronous toggle of a tree row was racing and winning. See
        # pyguitest-recorder's status.md.
        node = self.node()
        node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Expanded),
        )
        element = self.element(node)
        self.assertTrue(element.expandable)
        self.assertTrue(element.expanded)
        expand_collapse_id = uia._PATTERN_INTERFACES["expand collapse"][0]
        self.assertEqual(node.pattern_calls.count(expand_collapse_id), 1)

    def test_a_second_element_for_the_same_node_asks_again(self):
        # The cache lives on the Element, not the node -- two separate
        # Elements (as a fresh hit-test on the same point would hand back)
        # must not see each other's answers.
        node = self.node()
        node.add_pattern("toggle", FakePattern(toggle_state=uia.ToggleState_On))
        first = self.element(node)
        self.assertTrue(first.checked)
        second = self.element(node)
        self.assertTrue(second.checked)
        toggle_id = uia._PATTERN_INTERFACES["toggle"][0]
        self.assertEqual(node.pattern_calls.count(toggle_id), 2)

    def test_a_lookup_that_raised_is_asked_again_not_remembered(self):
        # VITAL -- keep this test. Without it the per-Element pattern cache
        # can silently remember a transient COM failure as "no such pattern",
        # and expanded/expand()/checked on that Element then lie for its
        # whole life -- in exactly the double-click race the cache was added
        # for.
        node = self.node()
        node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed),
        )
        element = self.element(node)
        node.failure = ComFailure("0x80131505: the provider timed out")
        self.assertFalse(element.expandable)
        node.failure = None
        self.assertTrue(element.expandable)
        self.assertFalse(element.expanded)

    def test_a_null_pattern_is_remembered_as_absent(self):
        # VITAL -- keep this test. A NULL pointer is the real Windows answer
        # for a pattern an element does not publish, and it *is* settled: if
        # it stopped being cached, every `actions` read would go back to
        # re-ask all seven patterns, undoing the round-trip saving above.
        node = self.node()
        asked = []

        def null_pattern(pattern_id):
            asked.append(pattern_id)
            return NullPointer()

        node.GetCurrentPattern = null_pattern
        element = self.element(node)
        self.assertFalse(element.expandable)
        self.assertIsNone(element.expanded)
        self.assertEqual(len(asked), 1)

    def test_the_pid_is_read_and_zero_reads_as_unknown(self):
        self.assertEqual(self.element(self.node(CurrentProcessId=4242)).pid, 4242)
        self.assertIsNone(self.element(self.node(CurrentProcessId=0)).pid)

    def test_alive_follows_whether_the_element_answers_at_all(self):
        self.assertTrue(self.element(self.node()).alive)
        stale = FakeElement(self.automation, failure=ComFailure("0x80040201: gone"))
        self.assertFalse(self.element(stale).alive)

    def test_a_child_carries_the_parent_and_the_session(self):
        parent = self.node(name="Window")
        self.add(parent, name="Save")
        session = object()
        element = self.element(parent, session)
        self.assertIsNone(element.parent)
        self.assertEqual([child.name for child in element.children], ["Save"])
        wrapper = element.children[0]
        self.assertIs(wrapper._session, session)
        self.assertIs(wrapper.parent.node, parent)

    def test_the_repr_reads_like_a_locator(self):
        self.assertEqual(
            repr(self.element(self.node(name="Save"))),
            "Element('push button', 'Save')",
        )


class TestElementActions(UiaTestCase):
    """Acting on an element, through its own patterns rather than the pointer."""

    def test_click_prefers_the_invoke_pattern(self):
        node = self.node(name="Save")
        invoke = node.add_pattern("invoke", FakePattern())
        node.add_pattern("toggle", FakePattern())
        self.element(node).click()
        self.assertEqual(invoke.calls, ["Invoke"])

    def test_click_falls_back_to_the_toggle_pattern(self):
        # A check box publishes Toggle and no Invoke, and `atspi.Element.click`
        # reaches it on Linux, so the same role has to keep working here.
        node = self.node(control_type=50002)
        toggle = node.add_pattern("toggle", FakePattern())
        self.element(node).click()
        self.assertEqual(toggle.calls, ["Toggle"])

    def test_click_falls_back_to_the_legacy_default_action(self):
        node = self.node()
        legacy = node.add_pattern("legacy", FakePattern())
        self.element(node).click()
        self.assertEqual(legacy.calls, ["DoDefaultAction"])

    def test_click_with_no_pattern_at_all_is_not_actionable(self):
        # An element from a backend directly: nothing to name, and no session
        # behind it to reach the pointer with, so the typed refusal stands and
        # says which of the two ways out to take.
        node = self.node(name="Kickoff")
        with self.assertRaises(ElementNotActionable) as caught:
            self.element(node).click()
        self.assertEqual(caught.exception.role, "push button")
        self.assertEqual(caught.exception.name, "Kickoff")
        self.assertIn("gui.click_element(element)", str(caught.exception))

    def test_click_via_action_only_uses_the_invoke_pattern(self):
        node = self.node(name="Save")
        invoke = node.add_pattern("invoke", FakePattern())
        node.add_pattern("toggle", FakePattern())
        self.element(node).click(via="action")
        self.assertEqual(invoke.calls, ["Invoke"])

    def test_click_via_action_with_no_pattern_is_a_typed_refusal(self):
        # via="action" forbids the pointer fallback, so an element that offers
        # no pattern raises instead of being clicked by coordinate.
        node = self.node(name="Kickoff")
        with self.assertRaises(ElementNotActionable) as caught:
            self.element(node).click(via="action")
        self.assertIn("forbids the pointer", str(caught.exception))

    def test_click_via_pointer_skips_the_published_pattern(self):
        # via="pointer" is the user pathway only: even an element that
        # publishes an Invoke pattern is clicked by coordinate instead, and
        # the pointer capabilities are declared up front.
        node = self.node(name="Save")
        node.add_pattern("invoke", FakePattern())
        session = mock.Mock(click_via="auto")
        element = self.element(node, session=session)
        element.click(via="pointer")
        session.click_element.assert_called_once_with(element)
        session.require.assert_called_once_with(
            Capability.ELEMENT_GEOMETRY,
            Capability.POINTER_MOVE,
            Capability.POINTER_BUTTON,
        )

    def test_click_via_action_requires_the_action_capability(self):
        # via="action" declares its need up front: a session without the
        # action capability fails loudly rather than at the action attempt.
        node = self.node(name="Save")
        node.add_pattern("invoke", FakePattern())
        session = mock.Mock(click_via="auto")
        element = self.element(node, session=session)
        element.click(via="action")
        session.require.assert_called_once_with(Capability.ELEMENT_ACTION)

    def test_double_click_via_action_is_a_refusal(self):
        # No toolkit publishes a double-click action, so via="action" is an
        # honest refusal instead of the silent pointer click that the default
        # performs.
        node = self.node(name="Save")
        with self.assertRaises(ElementNotActionable):
            self.element(node).double_click(via="action")

    def test_click_reports_a_pattern_that_refused_rather_than_trying_another(self):
        # A disabled button's Invoke really did fail, and quietly trying Toggle
        # instead would hide that.
        node = self.node()
        invoke = node.add_pattern("invoke", FakePattern())
        invoke.fail("Invoke")
        node.add_pattern("toggle", FakePattern())
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.element(node).click()
        self.assertIn("invoke pattern failed", str(caught.exception))

    def test_click_opens_a_combo_box_that_offers_nothing_else(self):
        # A native Win32 COMBOBOX publishes ExpandCollapse and no Invoke, no
        # Toggle and no default action, so clicking one -- which is what the
        # recorder generates for a real click on it -- had no route at all.
        # See `uia._CLICK_IS_AN_EXPAND`.
        node = self.node(control_type=50003)
        expand = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed),
        )
        self.element(node).click()
        self.assertEqual(expand.calls, ["Expand"])

    def test_click_on_an_open_combo_box_closes_it(self):
        # What the native control does with a second click, and what makes a
        # recorded click that dismissed the list replay as itself.
        node = self.node(control_type=50003)
        expand = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Expanded),
        )
        self.element(node).click()
        self.assertEqual(expand.calls, ["Collapse"])

    def test_click_on_a_combo_box_uses_its_own_expand_collapse_first(self):
        # The one reordering: a WinForms combo box advertises a default action
        # and then raises InvalidOperationException from it (measured live --
        # see `uia._CLICK_IS_AN_EXPAND`), so the widget's own ExpandCollapse is
        # the route, and the MSAA shim is not asked at all.
        node = self.node(control_type=50003)
        legacy = node.add_pattern("legacy", FakePattern())
        expand = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed),
        )
        self.element(node).click()
        self.assertEqual(expand.calls, ["Expand"])
        self.assertEqual(legacy.calls, [])

    def test_click_on_a_combo_box_without_expand_collapse_uses_the_default_action(self):
        # Not every provider publishes one: the shim is still behind it, which
        # is what keeps this a reordering rather than a replacement.
        node = self.node(control_type=50003)
        legacy = node.add_pattern("legacy", FakePattern())
        self.element(node).click()
        self.assertEqual(legacy.calls, ["DoDefaultAction"])

    def test_click_does_not_expand_a_tree_item(self):
        # The narrowness matters: a tree item publishes the same pattern, and
        # its click *selects* the row. Since nothing else is offered the answer
        # is the ordinary typed refusal, and the pattern is left alone.
        node = self.node(control_type=50024, name="Documents")
        expand = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed),
        )
        with self.assertRaises(ElementNotActionable) as caught:
            self.element(node).click()
        self.assertEqual(caught.exception.role, "tree item")
        self.assertEqual(expand.calls, [])

    def test_click_on_a_combo_box_whose_expand_refused_reports_the_refusal(self):
        # The loud-failure policy reaches the reordered route too: a pattern
        # that is there and refuses is reported rather than quietly handed to
        # the shim the ordering just skipped -- a disabled combo box's expand
        # really did fail, and a click reported as successful would be worse.
        node = self.node(control_type=50003)
        node.add_pattern("legacy", FakePattern())
        expand = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed),
        )
        expand.fail("Expand")
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.element(node).click()
        self.assertIn("expand pattern failed", str(caught.exception))

    def test_set_text_writes_through_the_value_pattern(self):
        node = self.node()
        value = node.add_pattern("value", FakePattern())
        self.element(node).set_text("hello")
        self.assertEqual(value.calls, [("SetValue", "hello")])

    def test_set_text_leaves_the_caret_after_the_text(self):
        node = self.node()
        node.add_pattern("value", FakePattern())
        whole = mock.Mock()
        node.add_pattern("text", mock.Mock(DocumentRange=whole))
        self.element(node).set_text("hello")
        self.assertEqual(
            whole.mock_calls,
            [
                mock.call.MoveEndpointByRange(
                    uia.TextPatternRangeEndpoint_Start,
                    whole,
                    uia.TextPatternRangeEndpoint_End,
                ),
                mock.call.Select(),
            ],
        )

    def test_an_edit_control_with_no_text_pattern_is_asked_by_message(self):
        # A WinForms text box given an accessible name, measured on Windows 10.
        for class_name, asked in (
            ("WindowsForms10.EDIT.app.0.3c8aa3d", True),
            ("WindowsForms10.COMBOBOX.app.0", False),
        ):
            with self.subTest(class_name=class_name):
                node = self.node(CurrentClassName=class_name)
                node.add_pattern("value", FakePattern())
                node.GetCurrentPropertyValue = {
                    uia.UIA_NativeWindowHandlePropertyId: 0x50
                }.get
                lib = mock.Mock()
                with mock.patch.object(uia._winapi, "user32", lambda lib=lib: lib):
                    self.element(node).set_text("hello")
                sent = [c.args[:2] for c in lib.SendMessageTimeoutW.call_args_list]
                self.assertEqual(sent, [(0x50, uia._winapi.EM_SETSEL)] if asked else [])

    def test_text_that_landed_is_not_undone_by_a_caret_that_would_not_move(self):
        node = self.node()
        value = node.add_pattern("value", FakePattern())
        whole = mock.Mock()
        whole.Select.side_effect = ComFailure("no")
        node.add_pattern("text", mock.Mock(DocumentRange=whole))
        self.element(node).set_text("hello")
        self.assertEqual(value.calls, [("SetValue", "hello")])

    def test_set_text_without_a_value_pattern_refuses_and_says_why(self):
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.element(self.node()).set_text("hello")
        self.assertIn("read-only", str(caught.exception))

    def test_focus_calls_set_focus(self):
        node = self.node()
        self.element(node).focus()
        self.assertEqual(node.focus_calls, 1)

    def test_focus_that_is_refused_is_a_typed_error(self):
        node = self.node()
        node.focus_failure = ComFailure("0x80004005: not focusable")
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.element(node).focus()
        self.assertIn("could not focus", str(caught.exception))

    def test_select_uses_the_selection_item_pattern(self):
        node = self.node()
        select = node.add_pattern("selection item", FakePattern())
        self.element(node).select()
        self.assertEqual(select.calls, ["Select"])

    def test_select_without_a_selection_pattern_refuses(self):
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.element(self.node()).select()
        self.assertIn("SelectionItem", str(caught.exception))

    def test_expand_calls_expand_on_a_collapsed_node(self):
        node = self.node()
        pattern = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed),
        )
        self.element(node).expand()
        self.assertEqual(pattern.calls, ["Expand"])

    def test_expand_is_a_no_op_once_already_expanded(self):
        # Some providers raise calling Expand() on an already-expanded node
        # rather than treating it as a no-op; checked first for that reason,
        # not only to match the at-spi backend's own idempotence.
        node = self.node()
        pattern = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Expanded),
        )
        self.element(node).expand()
        self.assertEqual(pattern.calls, [])

    def test_expand_without_an_expand_collapse_pattern_refuses(self):
        with self.assertRaises(ElementNotActionable) as caught:
            self.element(self.node()).expand()
        self.assertIn("ExpandCollapse", str(caught.exception))

    def test_collapse_calls_collapse_on_an_expanded_node(self):
        node = self.node()
        pattern = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Expanded),
        )
        self.element(node).collapse()
        self.assertEqual(pattern.calls, ["Collapse"])

    def test_collapse_is_a_no_op_once_already_collapsed(self):
        node = self.node()
        pattern = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed),
        )
        self.element(node).collapse()
        self.assertEqual(pattern.calls, [])

    def test_collapse_without_an_expand_collapse_pattern_refuses(self):
        with self.assertRaises(ElementNotActionable) as caught:
            self.element(self.node()).collapse()
        self.assertIn("ExpandCollapse", str(caught.exception))

    def test_do_action_performs_a_ui_automation_action(self):
        node = self.node()
        scroll = node.add_pattern("scroll item", FakePattern())
        self.element(node).do_action("scroll into view")
        self.assertEqual(scroll.calls, ["ScrollIntoView"])

    def test_do_action_accepts_at_spis_name_for_invoke(self):
        # A script written against the Linux backend says `click`, and UIA's
        # Invoke pattern is exactly what that means.
        node = self.node()
        invoke = node.add_pattern("invoke", FakePattern())
        self.element(node).do_action("click")
        self.assertEqual(invoke.calls, ["Invoke"])

    def test_do_action_with_an_unknown_name_lists_what_is_offered(self):
        node = self.node()
        node.add_pattern("invoke", FakePattern())
        with self.assertRaises(ValueError) as caught:
            self.element(node).do_action("teleport")
        self.assertIn("invoke", str(caught.exception))

    def test_do_action_that_this_element_does_not_publish_is_not_actionable(self):
        with self.assertRaises(ElementNotActionable) as caught:
            self.element(self.node(name="Cancel")).do_action("select")
        self.assertIn("select", str(caught.exception))

    def test_options_prefers_menu_items(self):
        node = self.node(control_type=50003)
        self.add(node, control_type=50011, name="Cut")
        self.assertEqual(
            [option.name for option in self.element(node).options()], ["Cut"]
        )

    def test_options_includes_checkable_menu_items(self):
        # A checkable entry is a `check menu item`, not a `menu item`, so a
        # lookup keyed on the plain role walked straight past it -- the
        # Role.MENU_ITEM_ROLES trio is what options() searches now.
        node = self.node(control_type=50003)
        self.add(node, control_type=50011, name="Cut")
        self.add(
            node,
            control_type=50011,
            name="Word Wrap",
            GetCurrentPropertyValue=lambda pid: (
                pid == uia.UIA_IsTogglePatternAvailablePropertyId
            ),
        )
        names = [option.name for option in self.element(node).options()]
        self.assertEqual(names, ["Cut", "Word Wrap"])

    def test_options_falls_back_to_list_items(self):
        node = self.node(control_type=50003)
        self.add(node, control_type=50007, name="First")
        self.assertEqual(
            [option.name for option in self.element(node).options()], ["First"]
        )

    def test_choose_expands_then_selects_the_named_item(self):
        combo = self.node(control_type=50003)
        expand = combo.add_pattern("expand collapse", FakePattern())
        item = self.add(combo, control_type=50007, name="Second")
        select = item.add_pattern("selection item", FakePattern())
        self.element(combo).choose("Second")
        self.assertEqual(expand.calls, ["Expand", "Collapse"])
        self.assertEqual(select.calls, ["Select"])

    def test_choose_clicks_an_item_that_publishes_no_selection_pattern(self):
        combo = self.node(control_type=50003)
        item = self.add(combo, control_type=50011, name="Open")
        invoke = item.add_pattern("invoke", FakePattern())
        self.element(combo).choose("Open")
        self.assertEqual(invoke.calls, ["Invoke"])

    def test_choose_finds_a_popup_item_outside_the_combo_box(self):
        # A UWP or WPF combo box puts its popup beside the window, not inside
        # the box, so the search falls back to the tree root.
        combo = self.node(control_type=50003)
        popup = self.add(self.automation.root, control_type=50009, name="Popup")
        item = self.add(popup, control_type=50011, name="Third")
        select = item.add_pattern("selection item", FakePattern())
        self.element(combo).choose("Third")
        self.assertEqual(select.calls, ["Select"])

    def test_choose_says_so_when_the_option_is_nowhere(self):
        with self.assertRaises(ElementNotFound) as caught:
            self.element(self.node(control_type=50003)).choose("Nowhere")
        self.assertIn("Nowhere", str(caught.exception))


class QuickWaits(UiaTestCase):
    """The waits in this backend cut to one read, for tests that sit them out."""

    def setUp(self):
        """Zero the three timeouts `_wait_until` is given."""
        super().setUp()
        for name in ("_LIST_OPEN_TIMEOUT", "_CHOICE_TIMEOUT", "_MENU_TIMEOUT"):
            patcher = mock.patch.object(uia, name, 0.0)
            patcher.start()
            self.addCleanup(patcher.stop)


class TestClickingAMenuEntryThatOpensAMenu(QuickWaits):
    """An entry leading to a menu is opened, whatever its Invoke claims."""

    def entry(self, parent_type, state=uia.ExpandCollapseState_Collapsed):
        """A menu entry under a parent of `parent_type`; its two patterns."""
        parent = self.add(self.automation.root, control_type=parent_type)
        node = self.add(parent, control_type=50011, name="File")
        invoke = node.add_pattern("invoke", FakePattern())
        expand = node.add_pattern(
            "expand collapse", FakePattern(expand_collapse_state=state)
        )
        return node, invoke, expand

    def test_it_is_expanded_and_not_invoked(self):
        node, invoke, expand = self.entry(50010)
        self.element(node).click()
        self.assertEqual((invoke.calls, expand.calls), ([], ["Expand"]))

    def test_a_second_click_in_a_menu_bar_closes_the_menu(self):
        node, invoke, expand = self.entry(50010, uia.ExpandCollapseState_Expanded)
        self.element(node).click()
        self.assertEqual((invoke.calls, expand.calls), ([], ["Collapse"]))

    def test_a_second_click_inside_a_menu_leaves_the_submenu_open(self):
        node, invoke, expand = self.entry(50009, uia.ExpandCollapseState_Expanded)
        self.element(node).click()
        self.assertEqual((invoke.calls, expand.calls), ([], []))

    def test_the_click_waits_until_the_menu_says_it_is_open(self):
        # A native Win32 menu says so some 45 ms after the call returned, and a
        # second click made before then would open it again.
        node, _, expand = self.entry(50010)
        expand.Expand = lambda: expand.calls.append("Expand")
        naps = []

        def nap(seconds):
            naps.append(seconds)
            if len(naps) == 2:
                expand.state["expand_collapse_state"] = uia.ExpandCollapseState_Expanded

        with (
            mock.patch.object(uia, "_MENU_TIMEOUT", 5.0),
            mock.patch.object(uia.time, "sleep", nap),
        ):
            self.element(node).click()
        self.assertEqual(len(naps), 2)

    def test_an_entry_that_opens_nothing_is_invoked_as_before(self):
        parent = self.add(self.automation.root, control_type=50009)
        node = self.add(parent, control_type=50011, name="Save")
        invoke = node.add_pattern("invoke", FakePattern())
        expand = node.add_pattern("expand collapse", FakePattern())
        self.element(node).click()
        self.assertEqual((invoke.calls, expand.calls), (["Invoke"], []))


class TestClickingAnItemSelectsIt(QuickWaits):
    """A list, tree or table item is selected where its Invoke did nothing."""

    def item(self, control_type=50007, **fields):
        """An item in a list in a window, publishing Invoke and Select."""
        window = self.add(self.automation.root, control_type=50032, name="App")
        holder = self.add(window, control_type=50008, name="Fruit")
        node = self.add(holder, control_type=control_type, name="Pear", **fields)
        invoke = node.add_pattern("invoke", FakePattern())
        select = node.add_pattern("selection item", FakePattern())
        return node, invoke, select

    def test_an_item_its_invoke_left_unselected_is_selected(self):
        for control_type, role in (
            (50007, "list item"),
            (50024, "tree item"),
            (50029, "table row"),
        ):
            with self.subTest(role=role):
                node, invoke, select = self.item(control_type)
                element = self.element(node)
                self.assertEqual(element.role, role)
                element.click()
                self.assertEqual(invoke.calls, ["Invoke"])
                self.assertEqual(select.calls, ["Select"])

    def test_an_item_its_invoke_selected_is_left_alone(self):
        node, invoke, select = self.item()
        invoke.Invoke = lambda: select.state.update(selected=True)
        self.element(node).click()
        self.assertEqual(select.calls, [])

    def test_a_selection_refused_after_invoke_is_not_an_error(self):
        # The Invoke may have been the point, and have taken the item away.
        node, invoke, select = self.item()
        select.fail("Select")
        self.element(node).click()
        self.assertEqual(invoke.calls, ["Invoke"])

    def test_a_disabled_item_is_refused_whether_or_not_it_is_selected(self):
        for selected in (False, True):
            with self.subTest(selected=selected):
                node = self.node(50007, "Pear", CurrentIsEnabled=False)
                select = node.add_pattern(
                    "selection item", FakePattern(selected=selected)
                )
                select.fail("Select")
                session = FakeSession()
                with self.assertRaises(CapabilityUnsupported):
                    self.element(node, session).click()
                self.assertEqual(session.clicked, [])

    def test_an_item_that_offers_no_selection_falls_back_as_before(self):
        session = FakeSession()
        element = self.element(self.node(control_type=50007, name="Pear"), session)
        element.click()
        self.assertEqual(session.clicked, [element])

    def test_a_button_is_not_selected(self):
        node = self.node(name="Save")
        node.add_pattern("invoke", FakePattern())
        select = node.add_pattern("selection item", FakePattern())
        self.element(node).click()
        self.assertEqual(select.calls, [])


class TestSelectingAQtTreeRow(QuickWaits):
    """Qt selects a nested tree item by its place in its parent, not the tree."""

    def row(self, framework="Qt", control_type=50024):
        """An item whose Select succeeds and selects some other one."""
        node = self.node(control_type, "Child A", CurrentFrameworkId=framework)
        select = node.add_pattern("selection item", FakePattern())
        select.Select = lambda: select.calls.append("Select")
        return node, select

    def session(self, select, clicks_select=True, reaches=True):
        """A session whose pointer click selects the row, or does not."""
        session = FakeSession(reaches=reaches)

        def click(element):
            session.clicked.append(element)
            select.state["selected"] = clicks_select

        session.click_element = click
        return session

    def test_select_and_click_go_on_to_the_pointer(self):
        for method in ("select", "click"):
            with self.subTest(method=method):
                node, select = self.row()
                session = self.session(select)
                element = self.element(node, session)
                getattr(element, method)()
                self.assertEqual(session.clicked, [element])
                self.assertTrue(element.selected)

    def test_a_row_that_was_selected_needs_no_pointer(self):
        node, select = self.row()
        select.Select = lambda: select.state.update(selected=True)
        session = self.session(select)
        self.element(node, session).select()
        self.assertEqual(session.clicked, [])

    def test_via_action_refuses_and_leaves_the_pointer_alone(self):
        node, select = self.row()
        session = self.session(select)
        session.click_via = "auto"
        session.require = mock.Mock()
        with self.assertRaises(ElementNotActionable) as caught:
            self.element(node, session).click(via="action")
        self.assertIn("another row", str(caught.exception))
        self.assertIn("forbids the pointer", str(caught.exception))
        self.assertEqual(session.clicked, [])

    def test_a_row_the_pointer_does_not_reach_is_refused(self):
        node, select = self.row()
        session = self.session(select, reaches=False)
        with self.assertRaises(ElementNotActionable) as caught:
            self.element(node, session).select()
        self.assertIn("scrolled out of view", str(caught.exception))
        self.assertEqual(session.clicked, [])

    def test_a_pointer_click_that_selected_nothing_is_refused(self):
        for method in ("select", "click"):
            with self.subTest(method=method):
                node, select = self.row()
                session = self.session(select, clicks_select=False)
                with self.assertRaises(ElementNotActionable) as caught:
                    getattr(self.element(node, session), method)()
                self.assertIn("did not select it", str(caught.exception))

    def test_only_a_qt_tree_is_checked(self):
        # An application is free to refuse a selection, and elsewhere the
        # Select went to the item it was called on.
        for framework, control_type in (("WPF", 50024), ("Qt", 50007)):
            with self.subTest(framework=framework, control_type=control_type):
                node, select = self.row(framework, control_type)
                session = self.session(select)
                self.element(node, session).select()
                self.assertEqual(select.calls, ["Select"])
                self.assertEqual(session.clicked, [])


class FakeComboBox:
    """A combo box that behaves the way one toolkit's does under automation.

    `commits` names the calls on an item that change the value: `Invoke`,
    `Select` or `DoDefaultAction`. Everything else an item offers returns
    success and does nothing, which is what the real ones do.
    """

    def __init__(self, case, framework, commits, *, text=True, reverts=False):
        """Build the box in a window of process 7, with its list closed."""
        self.case = case
        self.framework = framework
        self.commits = commits
        self.reverts = reverts
        self.before = None
        self.window = case.add(
            case.automation.root,
            control_type=50032,
            name="App",
            CurrentProcessId=7,
        )
        self.node = self.child(self.window, 50003, "Colour")
        # Anchored geometry, because `_popup_lists` verifies ownership by
        # it: the box sits at (10, 10)-(110, 30) and every desktop popup
        # this builder makes opens flush under it (see `child`), the way a
        # real drop-down opens against its box.
        self.node.CurrentBoundingRectangle = FakeRect(10, 10, 110, 30)
        self.lists = self.node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed),
        )
        self.lists.Collapse = self.close
        self.shown = FakePattern(value="Red")
        if text:
            self.node.add_pattern("value", self.shown)
        self.element = case.element(self.node, FakeSession())

    @property
    def value(self):
        """What the box shows."""
        return self.shown.state["value"]

    @property
    def is_open(self):
        """Whether the list is on screen."""
        state = self.lists.state["expand_collapse_state"]
        return state == uia.ExpandCollapseState_Expanded

    def child(self, parent, control_type, name, pid=7):
        """One element of this toolkit's, under `parent`."""
        node = self.case.add(
            parent,
            control_type=control_type,
            name=name,
            CurrentFrameworkId=self.framework,
            CurrentProcessId=pid,
        )
        if parent is self.case.automation.root and control_type != 50032:
            # A desktop popup list, opened against its box -- the anchored
            # rectangle `_popup_lists` demands before trusting it as ours.
            node.CurrentBoundingRectangle = FakeRect(10, 30, 110, 130)
        return node

    def item(self, parent, name="Blue", pid=7, select=True):
        """An item of the list, under `parent`; the calls made on it."""
        node = self.child(parent, 50007, name, pid)
        calls = []
        for key, method in (
            ("invoke", "Invoke"),
            ("selection item", "Select"),
            ("legacy", "DoDefaultAction"),
        ):
            if method == "Select" and not select:
                continue
            pattern = node.add_pattern(key, FakePattern())
            setattr(
                pattern,
                method,
                lambda m=method, p=pattern: self.act(m, p, name, calls),
            )
        return node, calls

    def act(self, method, pattern, name, calls):
        """One call on an item, with whatever this toolkit does for it."""
        calls.append(method)
        if method == "Select":
            pattern.state["selected"] = True
        if method not in self.commits:
            return
        self.before = self.value if self.is_open else None
        self.shown.state["value"] = name
        if method != "Select":
            self.close(keep=True)

    def close(self, keep=False):
        """Take the list down, putting the old value back where this one does."""
        self.lists.state["expand_collapse_state"] = uia.ExpandCollapseState_Collapsed
        if self.reverts and not keep and self.before is not None:
            self.shown.state["value"] = self.before


class TestDropDownLists(QuickWaits):
    """Choosing from a combo box, in the shape each toolkit gives one."""

    def native(self, framework="Win32", commits=("Invoke",)):
        """A box that keeps its list inside itself: Win32, and Qt."""
        box = FakeComboBox(self, framework, commits)
        holder = box.child(box.node, 50008, "Colour")
        return box, *box.item(holder)

    def winforms(self, commits=("Select",), **options):
        """A box whose list is a window of its own, straight on the desktop."""
        box = FakeComboBox(self, "WinForm", commits, reverts=True, **options)
        holder = box.child(self.automation.root, 50008, "Colour")
        return box, *box.item(holder)

    def wpf(self):
        """A box whose items are published twice, one of them a dead end."""
        box = FakeComboBox(self, "WPF", ("Select",), text=False)
        popup = box.child(self.automation.root, 50032, "")
        outside, _ = box.item(popup, select=False)
        _, calls = box.item(box.node)
        return box, outside, calls

    def test_anothers_open_list_in_the_process_is_not_this_boxs(self):
        # Process membership is not ownership: an unrelated list window of
        # the same process -- another combo box's popup still up --
        # carried a same-named item, and the desktop-first search listed
        # it ahead of this box's own. Choosing it changed the OTHER
        # control while this one kept its value and the caller got an
        # error on top. A popup must now sit anchored against this box's
        # rectangle before its items count (see `_popup_lists`).
        box = FakeComboBox(self, "WinForm", ("Select",), reverts=True)
        stray = box.child(self.automation.root, 50008, "Colour")
        stray.CurrentBoundingRectangle = FakeRect(10, 300, 110, 400)
        _, stray_calls = box.item(stray)
        holder = box.child(self.automation.root, 50008, "Colour")
        box.item(holder)
        box.element.choose("Blue")
        self.assertEqual((box.value, box.is_open), ("Blue", False))
        self.assertEqual(stray_calls, [])

    def test_a_failed_desktop_enumeration_still_searches_the_box(self):
        # The desktop walk that finds a WinForms popup is supplemental:
        # when it cannot even be enumerated, the box's own subtree is
        # still a usable search path, and failing choose() outright threw
        # away an answer it could reach. A box whose item really is
        # nowhere still refuses, through the search paths that remain.
        box, _, _calls = self.native()
        refusal = CapabilityUnsupported(
            Capability.ELEMENT_TREE, "uia", "the desktop would not answer"
        )
        with mock.patch.object(self.backend, "root_element", side_effect=refusal):
            box.element.choose("Blue")
        self.assertEqual(box.value, "Blue")

    def test_win32_takes_invoke_and_is_not_sent_a_select(self):
        # A Select changes what it shows and never tells the application.
        box, _, calls = self.native()
        box.element.choose("Blue")
        self.assertEqual((box.value, box.is_open), ("Blue", False))
        self.assertEqual(calls, ["Invoke"])

    def test_qt_takes_the_default_action(self):
        box, _, calls = self.native("Qt", ("DoDefaultAction",))
        box.element.choose("Blue")
        self.assertEqual((box.value, box.is_open), ("Blue", False))
        self.assertEqual(calls, ["Invoke", "Select", "DoDefaultAction"])

    def test_winforms_puts_the_value_back_and_is_asked_once_more(self):
        box, _, calls = self.winforms()
        box.element.choose("Blue")
        self.assertEqual((box.value, box.is_open), ("Blue", False))
        self.assertEqual(calls, ["Invoke", "Select", "Select"])

    def test_a_value_put_back_for_good_is_an_error(self):
        box, item, calls = self.winforms()
        select, _ = item.patterns[uia._PATTERN_INTERFACES["selection item"][0]]

        def only_while_open():
            calls.append("Select")
            if box.is_open:
                box.before, box.shown.state["value"] = box.value, "Blue"

        select.Select = only_while_open
        with self.assertRaises(ElementNotActionable) as caught:
            box.element.choose("Blue")
        self.assertIn("still shows 'Red'", str(caught.exception))
        self.assertEqual(calls, ["Invoke", "Select", "Select"])

    def test_a_winforms_list_that_closed_without_a_choice_is_not_a_choice(self):
        # What Invoke does on an editable box.
        box, item, calls = self.winforms()
        invoke, _ = item.patterns[uia._PATTERN_INTERFACES["invoke"][0]]

        def close_only():
            calls.append("Invoke")
            box.close(keep=True)

        invoke.Invoke = close_only
        box.element.choose("Blue")
        self.assertEqual((box.value, box.is_open), ("Blue", False))
        self.assertEqual(calls, ["Invoke", "Select"])

    def test_wpf_shows_no_text_and_its_item_answers_instead(self):
        box, _, calls = self.wpf()
        box.element.choose("Blue")
        self.assertEqual(calls, ["Invoke", "Select"])
        self.assertFalse(box.is_open)

    def test_a_route_that_refuses_is_followed_by_the_next(self):
        box, item, _ = self.native("Qt", ("DoDefaultAction",))
        invoke, _ = item.patterns[uia._PATTERN_INTERFACES["invoke"][0]]
        invoke.fail("Invoke")
        box.element.choose("Blue")
        self.assertEqual(box.value, "Blue")

    def test_a_disabled_item_is_refused_and_no_other_route_tried(self):
        box, item, calls = self.native("Qt", ("DoDefaultAction",))
        item.CurrentIsEnabled = False
        invoke, _ = item.patterns[uia._PATTERN_INTERFACES["invoke"][0]]
        invoke.fail("Invoke")
        with self.assertRaises(CapabilityUnsupported) as caught:
            box.element.choose("Blue")
        self.assertIn("is disabled", str(caught.exception))
        self.assertEqual((box.value, box.is_open, calls), ("Red", False, []))

    def test_a_disabled_qt_item_is_known_by_what_select_leaves(self):
        # Qt publishes it as enabled, and its default action closes the list.
        box, item, calls = self.native("Qt", ("DoDefaultAction",))
        select, _ = item.patterns[uia._PATTERN_INTERFACES["selection item"][0]]
        select.Select = lambda: calls.append("Select")
        with self.assertRaises(CapabilityUnsupported) as caught:
            box.element.choose("Blue")
        self.assertIn("is disabled", str(caught.exception))
        self.assertEqual((box.value, box.is_open), ("Red", False))
        self.assertEqual(calls, ["Invoke", "Select"])

    def test_the_same_item_of_another_process_is_not_taken(self):
        # The second place is where an open WinForms list puts everyone's: its
        # box claims the whole desktop as its descendants.
        for build, place in (
            (self.winforms, lambda box: self.automation.root),
            (self.native, lambda box: box.node),
        ):
            with self.subTest(build=build.__name__):
                self.automation.root.children.clear()
                box, _, _ = build()
                parent = place(box)
                stranger = box.child(parent, 50008, "Theirs", pid=8)
                parent.children.reverse()
                _, taken = box.item(stranger, pid=8)
                box.element.choose("Blue")
                self.assertEqual(taken, [])
                self.assertEqual(box.value, "Blue")

    def test_a_missing_option_closes_the_list_and_says_so(self):
        box, _, calls = self.native()
        with self.assertRaises(ElementNotFound) as caught:
            box.element.choose("Mauve")
        self.assertIn("Mauve", str(caught.exception))
        self.assertEqual((box.value, box.is_open, calls), ("Red", False, []))

    def test_a_missing_option_closes_a_list_with_no_expand_collapse(self):
        # The older WinForms accessibility support: no ExpandCollapse.
        box = FakeComboBox(self, "WinForm", ("Invoke",))
        del box.node.patterns[uia._PATTERN_INTERFACES["expand collapse"][0]]
        root = self.automation.root
        holder = box.child(root, 50008, "Colour")
        root.children.remove(holder)
        button = box.child(box.node, 50000, "Open")
        box.node.GetCurrentPropertyValue = {
            uia.UIA_NativeWindowHandlePropertyId: 0x50
        }.get

        def drop():
            # The button leaves the tree for as long as the list is up.
            box.node.children.remove(button)
            root.children.append(holder)

        button.add_pattern("invoke", FakePattern()).Invoke = drop
        sent = []

        def send(hwnd, message, wparam, *_):
            sent.append((hwnd, message, wparam))
            root.children.remove(holder)

        lib = mock.Mock(SendMessageTimeoutW=send)
        with (
            mock.patch.object(uia._winapi, "user32", lambda: lib),
            self.assertRaises(ElementNotFound),
        ):
            box.element.choose("Mauve")
        self.assertEqual(sent, [(0x50, uia._winapi.CB_SHOWDROPDOWN, 0)])
        self.assertNotIn(holder, root.children)

    def test_an_option_nothing_took_is_an_error_and_not_a_silent_miss(self):
        box, _, calls = self.native(commits=())
        with self.assertRaises(ElementNotActionable) as caught:
            box.element.choose("Blue")
        self.assertIn("still shows 'Red'", str(caught.exception))
        self.assertEqual(calls, ["Invoke", "Select", "DoDefaultAction"])
        self.assertFalse(box.is_open)

    def test_a_list_that_closed_counts_where_the_text_is_put_back(self):
        # A box an application uses as a menu: it acts, and shows "Red" again.
        box, item, calls = self.native()
        invoke, _ = item.patterns[uia._PATTERN_INTERFACES["invoke"][0]]

        def act_and_reset():
            calls.append("Invoke")
            box.close()

        invoke.Invoke = act_and_reset
        box.element.choose("Blue")
        self.assertEqual(calls, ["Invoke"])

    def test_select_and_click_on_an_open_lists_item_choose_it(self):
        for name, build in (
            ("win32", self.native),
            ("qt", lambda: self.native("Qt", ("DoDefaultAction",))),
            ("winforms", self.winforms),
        ):
            for method in ("select", "click"):
                with self.subTest(toolkit=name, method=method):
                    self.automation.root.children.clear()
                    box, item, _ = build()
                    box.element.expand()
                    getattr(self.element(item), method)()
                    self.assertEqual((box.value, box.is_open), ("Blue", False))

    def test_a_wpf_item_from_the_popup_window_is_looked_up_in_the_box(self):
        box, outside, calls = self.wpf()
        box.element.expand()
        self.element(outside).select()
        self.assertEqual(calls, ["Invoke", "Select"])
        self.assertFalse(box.is_open)

    def test_a_wpf_item_is_the_one_in_its_place_among_its_namesakes(self):
        for picked in range(3):
            with self.subTest(picked=picked):
                self.automation.root.children.clear()
                box, outside, calls = self.wpf()
                popup = self.automation.root.children[1]
                twins, taken = [outside], [calls]
                for _ in range(2):
                    twins.append(box.item(popup, select=False)[0])
                    taken.append(box.item(box.node)[1])
                box.element.expand()
                self.element(twins[picked]).select()
                self.assertEqual(
                    [bool(calls) for calls in taken],
                    [index == picked for index in range(3)],
                )

    def test_a_wpf_item_that_cannot_be_told_from_its_namesakes_is_refused(self):
        box, outside, calls = self.wpf()
        _, others = box.item(box.node)
        box.element.expand()
        with self.assertRaises(ElementNotActionable) as caught:
            self.element(outside).select()
        self.assertIn("2 items of that name", str(caught.exception))
        self.assertEqual((calls, others), ([], []))

    def test_an_item_of_another_control_is_not_a_choice_in_this_box(self):
        # The whole application is searched too, for a popup beside the window.
        for control_type, inside in ((50008, 50007), (50003, 50007), (50010, 50011)):
            with self.subTest(holder=control_type):
                self.automation.root.children.clear()
                box, _, _ = self.native()
                holder = box.child(box.window, control_type, "Other")
                node, taken = box.item(holder, name="Mauve")
                node.CurrentControlType = inside
                with self.assertRaises(ElementNotFound):
                    box.element.choose("Mauve")
                self.assertEqual((taken, box.is_open), ([], False))

    def test_a_popup_beside_the_window_is_not_mistaken_for_a_refilled_list(self):
        # Its item was never in the box, so its absence there proves nothing.
        box, _, _ = self.native("Qt", ("DoDefaultAction",))
        popup = box.child(self.automation.root, 50032, "")
        _, calls = box.item(popup, name="Mauve")
        box.element.choose("Mauve")
        self.assertEqual((box.value, box.is_open), ("Mauve", False))
        self.assertEqual(calls, ["Invoke", "Select", "DoDefaultAction"])

    def test_an_item_that_comes_late_is_waited_for_and_not_replaced(self):
        box, item, calls = self.native()
        late = box.node.children[0].children
        late.remove(item)
        _, taken = box.item(box.child(box.window, 50007, "Loose"))

        def publish(_seconds):
            if item not in late:
                late.append(item)

        with (
            mock.patch.object(uia, "_LIST_OPEN_TIMEOUT", 5.0),
            mock.patch.object(uia.time, "sleep", publish),
        ):
            box.element.choose("Blue")
        self.assertEqual((calls, taken), (["Invoke"], []))

    def test_a_choice_that_ends_the_box_or_its_item_was_taken(self):
        # An application that closes the window on it, or fills the list anew.
        for tag, raises, doomed in (
            ("window closed", False, "box"),
            ("window closed before the call answered", True, "box"),
            ("list filled anew", False, "item"),
        ):
            with self.subTest(tag):
                self.automation.root.children.clear()
                box, item, calls = self.native()
                invoke, _ = item.patterns[uia._PATTERN_INTERFACES["invoke"][0]]
                dead = box.node if doomed == "box" else item

                def end(node=dead, raises=raises, calls=calls):
                    calls.append("Invoke")
                    node.failure = ComFailure("0x80040201: not available")
                    del node.CurrentControlType
                    if raises:
                        raise RuntimeError("the element is gone")

                invoke.Invoke = end
                box.element.choose("Blue")
                self.assertEqual(calls, ["Invoke"])

    def test_a_list_filled_anew_took_the_choice_though_the_old_item_answers(self):
        # WPF and WinForms both keep answering for an item that was taken out,
        # and the box shows what it did before.
        for build in (self.winforms, self.wpf):
            for named in ("Blue", "Mauve"):
                with self.subTest(build=build.__name__, named=named):
                    self.automation.root.children.clear()
                    box, item, _ = build()
                    holder = self.automation.root.children[1]
                    if build == self.wpf:
                        holder = box.node
                        item = holder.children[-1]
                    pattern, _ = item.patterns[
                        uia._PATTERN_INTERFACES["selection item"][0]
                    ]

                    def refill(box=box, holder=holder, item=item, named=named):
                        holder.children.remove(item)
                        box.item(holder, name=named)

                    pattern.Select = refill
                    box.element.choose("Blue")
                    self.assertNotIn(item, holder.children)
                    self.assertFalse(box.is_open)

    def test_an_old_winforms_list_is_matched_to_the_box_it_is_named_after(self):
        # That accessibility support publishes no ExpandCollapse to ask.
        # Two of that name and there is no telling which, unless the other one
        # does publish it and says that it is closed.
        closed = FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed)
        for others, chosen in (([], True), ([None], False), ([closed], True)):
            with self.subTest(others=others):
                self.automation.root.children.clear()
                box, item, _ = self.winforms(("Invoke",))
                del box.node.patterns[uia._PATTERN_INTERFACES["expand collapse"][0]]
                for pattern in others:
                    other = box.child(box.window, 50003, "Colour")
                    if pattern is not None:
                        other.add_pattern("expand collapse", pattern)
                element = self.element(item)
                self.assertEqual(element._chosen_from_a_dropdown(), chosen)
                self.assertEqual(box.value, "Blue" if chosen else "Red")

    def test_an_ordinary_list_is_not_taken_for_a_drop_down(self):
        box, _, _ = self.winforms()
        box.element.expand()
        holder = box.child(box.window, 50008, "Fruit")
        item, calls = box.item(holder, name="Pear")
        self.element(item).select()
        self.assertEqual(calls, ["Select"])
        self.assertTrue(box.is_open)

    def test_a_click_on_a_box_without_expand_collapse_presses_its_button(self):
        node = self.node(control_type=50003, name="Colour")
        legacy = node.add_pattern("legacy", FakePattern())
        button = self.add(node, control_type=50000, name="Open")
        invoke = button.add_pattern("invoke", FakePattern())
        self.element(node).click()
        self.assertEqual((invoke.calls, legacy.calls), (["Invoke"], []))


class FakeRect:
    """The `RECT` UIA answers `CurrentBoundingRectangle` with."""

    def __init__(self, left, top, right, bottom):
        """Carry the four fields, as the real structure does."""
        self.left = left
        self.top = top
        self.right = right
        self.bottom = bottom


class TestGeometry(UiaTestCase):
    """Rectangles and hit-testing, in the one coordinate space there is."""

    def rect(self, node, left, top, right, bottom):
        """Give `node` a screen rectangle and hand it back."""
        node.CurrentBoundingRectangle = FakeRect(left, top, right, bottom)
        return node

    def test_extents_converts_the_rectangle_to_an_origin_and_a_size(self):
        node = self.rect(self.node(), 10, 20, 110, 70)
        self.assertEqual(self.backend.extents(self.element(node)), (10, 20, 100, 50))

    def test_an_empty_rectangle_is_none(self):
        # Everything not laid out answers an empty rectangle; a zero-sized box
        # at the origin would be a plausible-looking lie.
        node = self.rect(self.node(), 0, 0, 0, 0)
        self.assertIsNone(self.backend.extents(self.element(node)))

    def test_a_rectangle_a_provider_refuses_is_none(self):
        node = FakeElement(self.automation, CurrentControlType=50000)
        self.assertIsNone(self.backend.extents(self.element(node)))

    def test_element_at_descends_to_the_deepest_element_covering_the_point(self):
        window = self.rect(
            self.add(self.automation.root, name="Window"), 0, 0, 800, 600
        )
        self.rect(self.add(window, name="Save"), 100, 100, 200, 140)
        self.automation.point_answer = window
        self.assertEqual(self.backend.element_at(150, 120).name, "Save")

    def test_element_at_keeps_what_it_found_when_the_children_cannot_be_listed(self):
        window = self.rect(
            self.add(self.automation.root, name="Window"), 0, 0, 800, 600
        )
        window.find_failure = OSError("E_FAIL")
        self.automation.point_answer = window
        self.assertEqual(self.backend.element_at(150, 120).name, "Window")

    def test_an_or_missing_a_part_does_not_narrow(self):
        # Over the parts that were built it would leave out what the other
        # one matches, and the search would answer with too little.
        part = FakeCondition(("one",))
        self.assertIsNone(self.backend._or([part, None]))
        self.assertIs(self.backend._or([part]), part)

    def test_an_unnamed_control_type_is_found_by_the_role_it_reads_back_as(self):
        odd = self.add(self.automation.root, name="Odd")
        odd.CurrentControlType = 50099
        self.add(self.automation.root, name="Plain")
        (found,) = self.backend.find_elements(role="unknown")
        self.assertEqual((found.role, found.name), ("unknown", "Odd"))

    def test_element_at_stops_where_no_child_covers_the_point(self):
        window = self.rect(
            self.add(self.automation.root, name="Window"), 0, 0, 800, 600
        )
        self.rect(self.add(window, name="Save"), 100, 100, 200, 140)
        self.automation.point_answer = window
        self.assertEqual(self.backend.element_at(400, 300).name, "Window")

    def test_element_at_rejects_an_element_that_does_not_cover_the_point(self):
        # A provider reporting a rectangle it does not cover cannot be checked
        # any other way, and an answer that is demonstrably elsewhere is worse
        # than None.
        node = self.rect(self.add(self.automation.root, name="Elsewhere"), 0, 0, 10, 10)
        self.automation.point_answer = node
        self.assertIsNone(self.backend.element_at(500, 500))

    def tab_bar(self):
        """A tab bar with a scroll button drawn over the end of its last tab."""
        bar = self.rect(
            self.add(self.automation.root, name="", CurrentControlType=50018),
            0,
            60,
            1024,
            90,
        )
        tab = self.add(bar, name="Image Search", CurrentControlType=50019)
        self.rect(tab, 900, 60, 1020, 90)
        button = self.add(bar, name="Scroll Right", CurrentControlType=50000)
        self.rect(button, 940, 60, 980, 90)
        self.automation.point_answer = bar
        return bar, tab, button

    def test_element_at_names_the_scroll_button_drawn_over_a_tab(self):
        self.tab_bar()
        self.assertEqual(self.backend.element_at(960, 75).name, "Scroll Right")
        # Beside the button, the tab still answers.
        self.assertEqual(self.backend.element_at(910, 75).name, "Image Search")

    def test_element_at_keeps_the_tab_under_anything_but_a_button(self):
        _bar, _tab, button = self.tab_bar()
        button.CurrentControlType = 50020
        self.assertEqual(self.backend.element_at(960, 75).name, "Image Search")

    def test_element_at_keeps_a_control_that_is_not_a_tab(self):
        # Two overlapping controls of any other kind stay in the provider's order.
        _bar, tab, _button = self.tab_bar()
        tab.CurrentControlType = 50002
        self.assertEqual(self.backend.element_at(960, 75).name, "Image Search")

    def test_element_at_keeps_a_tab_whose_bar_will_not_answer(self):
        _bar, tab, _button = self.tab_bar()
        del self.automation.walker.parents[tab]
        self.assertEqual(self.backend.element_at(960, 75).name, "Image Search")

    def test_element_at_is_none_where_nothing_claims_the_point(self):
        self.automation.point_answer = None
        self.assertIsNone(self.backend.element_at(1, 1))

    def test_the_documented_race_under_the_point_is_none(self):
        # UIA_E_ELEMENTNOTAVAILABLE: the element under the point was removed
        # before it could be read, which is ordinary on a live desktop.
        self.automation.point_failure = ComFailure("0x80040201")
        self.assertIsNone(self.backend.element_at(1, 1))

    def test_the_point_is_built_from_the_typelib_structure_when_there_is_one(self):
        self.backend._client.POINT = FakePoint
        self.backend.element_at(7, 9)
        point = self.automation.point_calls[-1]
        self.assertIsInstance(point, FakePoint)
        self.assertEqual((point.x, point.y), (7, 9))

    def test_the_point_falls_back_to_this_packages_own_structure(self):
        # A typelib carrying no POINT of its own: `_winapi`'s declaration is
        # the same two LONGs, where a structure of another class is a TypeError.
        self.backend.element_at(7, 9)
        point = self.automation.point_calls[-1]
        self.assertEqual((point.x, point.y), (7, 9))


class FakeSession:
    """A Session, as far as an element needs one: somewhere to delegate to."""

    def __init__(self, extents=(10, 20, 30, 40), reaches=True):
        """Start with nothing double-clicked and one rectangle to hand out."""
        self.double_clicked = []
        self.clicked = []
        self._extents = extents
        self._reaches = reaches

    def pointer_reaches(self, element):
        """Whether a click on `element` would land on it, as a test decided."""
        return self._reaches

    def double_click_element(self, element):
        """Record the element a caller asked to double-click."""
        self.double_clicked.append(element)

    def extents(self, element):
        """The rectangle `element` publishes, or None where it publishes none."""
        return self._extents

    def click_element(self, element):
        """Record the element a caller asked to click through the pointer."""
        self.clicked.append(element)


class TestSessionBinding(UiaTestCase):
    """double_click is the pointer's job, and the pointer is the session's."""

    def test_double_click_delegates_to_the_session(self):
        session = FakeSession()
        element = self.element(self.node(name="Save"), session)
        element.double_click()
        self.assertEqual(session.double_clicked, [element])

    def test_double_click_without_a_session_says_where_to_get_one(self):
        element = self.element(self.node(name="Save"))
        with self.assertRaises(PyGUITestError) as caught:
            element.double_click()
        self.assertIn("gui.double_click_element(element)", str(caught.exception))

    def test_a_session_the_binder_is_offered_is_recorded(self):
        session = FakeSession()
        element = self.element(self.node())
        element._bind_session(session)
        self.assertIs(element._session, session)

    def test_an_element_found_while_walking_carries_the_session_on(self):
        session = FakeSession()
        parent = self.node(name="Window")
        self.add(parent, name="Save")
        element = self.element(parent, session)
        self.assertIs(element.children[0]._session, session)
        self.assertIs(element.child(name="Save")._session, session)
        self.assertIs(element.parent, None)
        self.assertIs(element.find(name="Save")[0]._session, session)

    def test_an_element_from_the_backend_directly_has_no_session(self):
        # find_elements hands back what COM gave it; only the wrappers a session
        # or an element make carry one, which is what double_click complains
        # about rather than silently doing nothing.
        self.assertEqual(self.backend.find_elements(), [])
        self.automation.root.children.append(self.node(name="Save"))
        self.assertIsNone(self.backend.find_elements()[0]._session)


class TestClickWithoutAPattern(UiaTestCase):
    """`click` where UI Automation publishes nothing at all.

    The measured case is a `SysListView32` *cell*: its only advertised action is
    the legacy MSAA shim, and for that control the shim declares no action, so a
    recorded click had no accessible route to name. An element that offers
    nothing is clicked by coordinate instead -- the element stays the locator --
    which is the step the refusal used to only advise.
    """

    def test_a_click_with_no_pattern_clicks_by_coordinate_through_the_session(self):
        session = FakeSession()
        element = self.element(self.node(name="Gamma"), session)
        element.click()
        self.assertEqual(session.clicked, [element])

    def test_a_click_with_no_pattern_and_no_rectangle_stays_not_actionable(self):
        # Nothing to name and nothing to aim at: the typed refusal is the honest
        # answer, and it is still what a caller catches rather than a new error
        # type. The hint names the closed route, not a click that would land
        # somewhere arbitrary.
        session = FakeSession(extents=None)
        element = self.element(self.node(name="Gamma"), session)
        with self.assertRaises(ElementNotActionable) as caught:
            element.click()
        self.assertIn("no rectangle", str(caught.exception))
        self.assertEqual(session.clicked, [])

    def test_a_pattern_that_refused_is_not_fallen_through_to_the_pointer(self):
        # The loud-failure policy, which the coordinate fallback must not soften:
        # a disabled button's Invoke really did fail, and a coordinate click
        # would be the click-reported-as-successful this package refuses to
        # trade for a convenience.
        session = FakeSession()
        node = self.node(name="Save")
        node.add_pattern("invoke", FakePattern()).fail("Invoke")
        element = self.element(node, session)
        with self.assertRaises(CapabilityUnsupported):
            element.click()
        self.assertEqual(session.clicked, [])

    def test_a_failing_legacy_catch_all_degrades_to_the_pointer(self):
        # The one exception to the loud-failure policy, and the live case that
        # forced the split: LegacyIAccessible exists on nearly every element,
        # and its DoDefaultAction fails on the ones with no real action --
        # measured on Windows 10 19045, where a recorded click on a plain
        # label replayed into COR_E_INVALIDOPERATION and the generated script
        # died, though the human click it transcribed works on any element. A
        # failing catch-all is the same answer as a missing one; Invoke and
        # Toggle above keep raising, because theirs is a real refusal.
        session = FakeSession()
        node = self.node(name="Gamma")
        node.add_pattern("legacy", FakePattern()).fail("DoDefaultAction")
        element = self.element(node, session)
        element.click()
        self.assertEqual(session.clicked, [element])

    def test_a_failing_legacy_catch_all_still_raises_under_via_action(self):
        # via='action' forbids the pointer, so the failure must surface
        # rather than be swallowed into a silent no-op.
        node = self.node(name="Gamma")
        node.add_pattern("legacy", FakePattern()).fail("DoDefaultAction")
        session = mock.Mock(click_via="auto")
        element = self.element(node, session=session)
        with self.assertRaises(CapabilityUnsupported):
            element.click(via="action")
        session.click_element.assert_not_called()

    def test_a_combo_boxes_expand_refusal_is_not_fallen_through_either(self):
        # The reordered route is still a refusal: an element that *published*
        # something and had it fail is never handed to the pointer.
        session = FakeSession()
        node = self.node(control_type=50003, name="Country")
        node.add_pattern("legacy", FakePattern())
        expand = node.add_pattern(
            "expand collapse",
            FakePattern(expand_collapse_state=uia.ExpandCollapseState_Collapsed),
        )
        expand.fail("Expand")
        with self.assertRaises(CapabilityUnsupported):
            self.element(node, session).click()
        self.assertEqual(session.clicked, [])


class TestAWithinSearchCoversTheProcessPopups(UiaTestCase):
    """`within=` finds what Windows parks outside the window: open menus.

    A Win32 context menu is its own `#32768` toplevel and a WPF/UWP popup a
    toplevel Menu, both rooted at the desktop -- unlike AT-SPI, which parents
    an application's menus inside its own tree. Measured on Windows 10 19045:
    a generated script's `gui.menu_item("Do Thing", within=window)` --
    transcribed from a real recorded click in that window's own context menu
    -- raised ElementNotFound on replay, because the subtree walk can never
    reach the popup.
    """

    def _window(self, pid=7001):
        return self.add(
            self.automation.root,
            control_type=50032,
            name="App",
            CurrentProcessId=pid,
        )

    def _popup(self, pid=7001, class_name="#32768", control_type=50009):
        return self.add(
            self.automation.root,
            control_type=control_type,
            name="Context",
            CurrentProcessId=pid,
            CurrentClassName=class_name,
        )

    def test_a_menu_item_in_a_32768_popup_is_found_within_the_window(self):
        window = self._window()
        popup = self._popup()
        self.add(popup, control_type=50011, name="Do Thing", CurrentProcessId=7001)
        found = self.backend.find_elements(
            role="menu item", name="Do Thing", within=self.element(window)
        )
        self.assertEqual([e.name for e in found], ["Do Thing"])

    def test_a_toplevel_menu_popup_counts_even_without_the_win32_class(self):
        # The WPF/UWP shape: a toplevel whose control type is Menu, with an
        # ordinary class name. The popup root itself is a candidate too.
        window = self._window()
        self._popup(class_name="PopupHost", control_type=50009)
        found = self.backend.find_elements(
            role="menu", name="Context", within=self.element(window)
        )
        self.assertEqual([e.name for e in found], ["Context"])

    def test_another_processes_popup_stays_out_of_the_answer(self):
        window = self._window(pid=7001)
        popup = self._popup(pid=9999)
        self.add(popup, control_type=50011, name="Do Thing", CurrentProcessId=9999)
        found = self.backend.find_elements(
            role="menu item", name="Do Thing", within=self.element(window)
        )
        self.assertEqual(found, [])

    def test_an_in_window_match_still_wins_over_the_popup(self):
        window = self._window()
        inside = self.add(
            window, control_type=50011, name="Do Thing", CurrentProcessId=7001
        )
        popup = self._popup()
        self.add(popup, control_type=50011, name="Do Thing", CurrentProcessId=7001)
        found = self.backend.find_elements(
            role="menu item", name="Do Thing", within=self.element(window)
        )
        self.assertEqual(len(found), 2)
        self.assertIs(found[0].node, inside)

    def test_a_non_window_scope_stays_its_own_subtree(self):
        # "Within this entry" means the entry's subtree and nothing more: a
        # floating menu is no part of a text field, and matching one there
        # would answer a search with an element the caller scoped away.
        window = self._window()
        entry = self.add(window, control_type=50004, name="Name", CurrentProcessId=7001)
        popup = self._popup()
        self.add(popup, control_type=50011, name="Do Thing", CurrentProcessId=7001)
        found = self.backend.find_elements(
            role="menu item", name="Do Thing", within=self.element(entry)
        )
        self.assertEqual(found, [])

    def test_a_menu_scope_sees_its_sibling_submenu_popups(self):
        # A submenu is its own #32768 toplevel, exactly like its parent menu
        # -- so walking an open menu has to see the submenu it spawned.
        parent = self._popup()
        submenu = self._popup()
        self.add(submenu, control_type=50011, name="Nested", CurrentProcessId=7001)
        found = self.backend.find_elements(
            role="menu item", name="Nested", within=self.element(parent)
        )
        self.assertEqual([e.name for e in found], ["Nested"])

    def test_a_menu_scope_does_not_answer_with_itself(self):
        # A menu scope is itself a desktop-level popup, so the supplemental
        # listing rediscovers it -- and the subtree search already covered
        # it. Unexcluded, find(role="menu", name=scope.name, within=scope)
        # answered with the scope, and a child lookup could return the very
        # menu it was scoped to.
        menu = self._popup()
        self.add(menu, control_type=50011, name="Do Thing", CurrentProcessId=7001)
        found = self.backend.find_elements(
            role="menu", name="Context", within=self.element(menu)
        )
        self.assertEqual(found, [])

    def test_an_ordinary_window_is_not_walked_as_a_popup_by_a_lying_provider(self):
        # The desktop listing's conditions are hints exactly as a search's
        # are (see test_a_provider_that_ignores_the_narrowing_is_still_
        # checked): a provider may answer them with every toplevel it has,
        # so eligibility -- the #32768 class or the Menu control type -- is
        # re-asked per candidate. Trusted, window B's whole subtree was
        # walked as if it were window A's open popup.
        window = self._window()
        other = self.add(
            self.automation.root,
            control_type=50032,
            name="Other",
            CurrentProcessId=7001,
        )
        self.add(other, control_type=50011, name="Do Thing", CurrentProcessId=7001)
        root = self.automation.root
        root.FindAll = lambda _scope, _condition: FakeArray(list(root.children))
        found = self.backend.find_elements(
            role="menu item", name="Do Thing", within=self.element(window)
        )
        self.assertEqual(found, [])

    def test_another_windows_popup_stays_out_even_in_the_same_process(self):
        # Two windows of one process, each able to open a menu: a pid test
        # alone would answer a within=A search with window B's open menu
        # item. Ownership is the discriminator -- a popup is owned by the
        # window that opened it.
        anchors = {100: 100, 200: 200, 300: 200}
        with mock.patch.object(uia, "_owner_anchor", anchors.get):
            window_a = self.add(
                self.automation.root,
                control_type=50032,
                name="A",
                CurrentProcessId=7001,
                CurrentNativeWindowHandle=100,
            )
            popup_of_b = self._popup()
            popup_of_b.CurrentNativeWindowHandle = 300  # owned by window B
            self.add(
                popup_of_b, control_type=50011, name="Do Thing", CurrentProcessId=7001
            )
            found = self.backend.find_elements(
                role="menu item", name="Do Thing", within=self.element(window_a)
            )
        self.assertEqual(found, [])

    def test_an_unowned_popup_is_kept_as_unverifiable(self):
        # WPF parents a menu's popup to a window only when it can connect
        # to the foreground window, so a menu opened from a background
        # window is a desktop toplevel with a real HWND and NO owner: it
        # anchors to itself, which must read as "cannot tell", never as
        # "another window's".
        anchors = {100: 100, 300: 300}  # the popup's chain roots at itself
        with mock.patch.object(uia, "_owner_anchor", anchors.get):
            window = self.add(
                self.automation.root,
                control_type=50032,
                name="App",
                CurrentProcessId=7001,
                CurrentNativeWindowHandle=100,
            )
            popup = self._popup()
            popup.CurrentNativeWindowHandle = 300
            self.add(popup, control_type=50011, name="Do Thing", CurrentProcessId=7001)
            found = self.backend.find_elements(
                role="menu item", name="Do Thing", within=self.element(window)
            )
        self.assertEqual([e.name for e in found], ["Do Thing"])

    def test_unreadable_ownership_keeps_the_popup(self):
        # "Cannot tell" must not cost the common case its answer: a popup
        # with no hwnd (or an unreadable owner chain) anchors to None and is
        # kept, exactly as the whole search behaves where user32 cannot be
        # asked at all.
        anchors = {100: 100}
        with mock.patch.object(uia, "_owner_anchor", anchors.get):
            window = self.add(
                self.automation.root,
                control_type=50032,
                name="App",
                CurrentProcessId=7001,
                CurrentNativeWindowHandle=100,
            )
            popup = self._popup()  # no CurrentNativeWindowHandle at all
            self.add(popup, control_type=50011, name="Do Thing", CurrentProcessId=7001)
            found = self.backend.find_elements(
                role="menu item", name="Do Thing", within=self.element(window)
            )
        self.assertEqual([e.name for e in found], ["Do Thing"])

    def test_a_popup_that_dies_mid_walk_keeps_the_subtree_answer(self):
        # Menus close between discovery and the walk -- supplemental means
        # supplemental, so the within-subtree matches must stand whatever a
        # popup does.
        window = self._window()
        inside = self.add(
            window, control_type=50011, name="Do Thing", CurrentProcessId=7001
        )
        popup = self._popup()
        popup.find_failure = ComFailure("0x80070005: the popup is gone")
        found = self.backend.find_elements(
            role="menu item", name="Do Thing", within=self.element(window)
        )
        self.assertEqual(len(found), 1)
        self.assertIs(found[0].node, inside)

    def test_a_desktop_wide_search_is_unchanged(self):
        # With no `within` the popups are already under the desktop root, so
        # the extra walk must not run and must not duplicate them.
        popup = self._popup()
        self.add(popup, control_type=50011, name="Do Thing", CurrentProcessId=7001)
        found = self.backend.find_elements(role="menu item", name="Do Thing")
        self.assertEqual([e.name for e in found], ["Do Thing"])


class TestTreesThatLie(UiaTestCase):
    """Trees whose shape and properties are not what they claim to be.

    Every case here is a shape a real provider produces rather than a
    hypothetical: a container reporting each of its children at the origin with
    no size -- measured on GTK4 under at-spi, and the reason `_rect` refuses an
    empty rectangle rather than answering with a box at (0, 0) -- a slot an
    element array could not fill, a condition a provider answers with more than
    was asked, one name in two windows of one process, an element that closes
    between the search and the read, and a parent chain that loops. Writing them
    found two things: a NULL pointer reaching a caller as an element, and a name
    that is not text reaching a regex filter as a `TypeError`. See the
    CHANGELOG.
    """

    def rect(self, node, left, top, right, bottom):
        """Give `node` a screen rectangle and hand it back."""
        node.CurrentBoundingRectangle = FakeRect(left, top, right, bottom)
        return node

    def test_a_container_whose_children_are_all_at_the_origin_hit_tests_as_itself(self):
        # A real toolkit does this: GTK4 reports every child of a container at
        # (0, 0) with no size at all. Descending into one would answer with a
        # box at the origin that covers nothing, so the point is covered by the
        # container and by nothing inside it -- which is the answer.
        window = self.rect(
            self.add(self.automation.root, name="Window", CurrentControlType=50033),
            100,
            100,
            500,
            400,
        )
        for _ in range(3):
            self.rect(self.add(window, name="cell"), 0, 0, 0, 0)
        self.automation.point_answer = window
        self.assertEqual(self.backend.element_at(300, 250).node, window)

    def test_a_child_that_reports_its_parent_as_its_own_child_cannot_spin(self):
        # A stale reference, or a provider that has lost track of its tree: the
        # child lists the window it sits in as one of its own children. The
        # descent is bounded, so it comes back with an element from this tree
        # rather than spinning or recursing until the stack goes.
        window = self.rect(
            self.add(self.automation.root, name="Window", CurrentControlType=50033),
            0,
            0,
            400,
            300,
        )
        child = self.rect(self.add(window, name="pane"), 0, 0, 400, 300)
        child.children.append(window)
        self.automation.point_answer = window
        self.assertIn(self.backend.element_at(200, 150).node, (window, child))

    def test_a_null_pointer_in_a_search_result_is_not_an_element(self):
        # The element array's own version of the bug `_parent` records: a
        # provider that cannot fill a slot answers with a pointer to address
        # zero, which is an ordinary Python object. Wrapping one put an element
        # that is nowhere on the desktop into a search's answer -- name "",
        # role "unknown", alive False -- where a caller cannot tell it from a
        # real element that has gone quiet.
        real = self.add(self.automation.root, name="Save")
        self.automation.root.FindAll = lambda _scope, _condition: FakeArray(
            list(self.automation.root.children) + [NullPointer()]
        )
        found = self.backend.find_elements()
        self.assertEqual([element.node for element in found], [real])

    def test_a_provider_that_ignores_the_narrowing_is_still_checked(self):
        # The pushed-down condition is a hint, and a provider is free to answer
        # it with everything it has: the predicate after the search is what
        # makes the answer right, which is the half a provider can lie about.
        self.add(self.automation.root, name="Save")
        self.add(self.automation.root, name="Cancel")
        self.automation.root.FindAll = lambda _scope, _condition: FakeArray(
            list(self.automation.root.children)
        )
        found = self.backend.find_elements(name="Save")
        self.assertEqual([element.name for element in found], ["Save"])

    def test_a_name_that_is_not_a_string_is_not_a_name(self):
        # A provider that answers CurrentName with a number has not named the
        # element, and a regex filter over it is "no match" rather than a
        # TypeError raised out of a search.
        liar = self.add(self.automation.root, name=17)
        self.assertEqual(self.element(liar).name, "")
        self.assertEqual(self.backend.find_elements(name=re.compile("1")), [])

    def test_one_name_in_two_windows_is_found_once_per_window(self):
        # Two windows of one process, which is the ordinary shape of an editor
        # and the shape a resolution path has to be able to tell apart: an
        # unscoped search sees both in tree order, and a scoped one sees the
        # window it was told about.
        first = self.add(self.automation.root, name="Editor", CurrentControlType=50033)
        second = self.add(self.automation.root, name="Editor", CurrentControlType=50033)
        save_first = self.add(first, name="Save")
        save_second = self.add(second, name="Save")
        self.assertEqual(
            [element.node for element in self.backend.find_elements(name="Save")],
            [save_first, save_second],
        )
        self.assertEqual(
            [
                element.node
                for element in self.backend.find_elements(
                    name="Save", within=self.element(second)
                )
            ],
            [save_second],
        )

    def test_a_popup_that_closed_is_not_clicked_at_a_stale_rectangle(self):
        # The other half of the closing-popup case, from the caller's side: the
        # element they hold has gone, so it publishes no rectangle and no
        # action, and the coordinate fallback refuses rather than aiming at
        # wherever the popup used to be.
        gone = FakeElement(self.automation, failure=ComFailure("0x80040201"))
        session = FakeSession(extents=None)
        with self.assertRaises(ElementNotActionable):
            self.element(gone, session).click()
        self.assertEqual(session.clicked, [])

    def test_a_rectangle_that_is_inside_out_is_not_a_rectangle(self):
        # A minimized window, or one mid-animation: corners the wrong way round
        # are not a negative rectangle, they are no rectangle, and a click by
        # coordinate has nowhere to land rather than a plausible place.
        node = self.rect(self.node(name="Window"), 400, 300, 100, 100)
        self.assertIsNone(self.backend.extents(self.element(node)))

    def test_a_parent_chain_that_loops_answers_no_rather_than_spinning(self):
        # Two elements each reporting the other as its parent, asked about a
        # third: the walk is bounded, and False is the honest answer about a
        # relation that cannot be settled.
        first = self.node(name="A")
        second = self.node(name="B")
        third = self.node(name="C")
        self.automation.walker.parents[first] = second
        self.automation.walker.parents[second] = first
        self.assertFalse(self.element(third).is_ancestor_of(self.element(first)))


class TestTheTree(UiaTestCase):
    """Walking up and down, which is what makes a predicate useful."""

    def test_children_are_searched_in_the_control_view_at_child_scope(self):
        parent = self.node()
        self.add(parent, name="One")
        self.add(parent, name="Two")
        names = [child.name for child in self.element(parent).children]
        self.assertEqual(names, ["One", "Two"])
        scope, condition = parent.finds[-1]
        self.assertEqual(scope, uia.TreeScope_Children)
        self.assertIs(condition, self.automation.view)

    def test_the_root_element_is_the_desktop_element(self):
        self.assertIs(self.backend.root_element().node, self.automation.root)

    def test_the_root_has_no_parent(self):
        # Regression, found live: COM answers the root's parent with a NULL
        # pointer, not None, so `is None` never fired and this came back as
        # Element('unknown', '') -- an element wrapping address zero, whose
        # every property answers its empty default. See uia._null_to_none.
        self.assertIsNone(self.element(self.automation.root).parent)

    def test_a_null_pointer_is_not_mistaken_for_an_element(self):
        # The distinction itself, asserted once where it is legible: a NULL
        # pointer is falsy and is not None, which is the whole trap.
        from pyguitest.backends import uia

        null = NullPointer()
        self.assertIsNotNone(null)
        self.assertFalse(null)
        self.assertIsNone(uia._null_to_none(null))
        self.assertIsNone(uia._null_to_none(None))
        kept = object()
        self.assertIs(uia._null_to_none(kept), kept)

    def test_a_parent_that_will_not_answer_is_none(self):
        parent = self.node()
        child = self.add(parent, name="Save")
        self.automation.walker.failure = ComFailure("0x80004005: gone")
        self.assertIsNone(self.element(child).parent)

    def test_is_ancestor_of_walks_up_comparing_elements(self):
        window = self.node(name="Window")
        button = self.add(window, name="Save")
        element = self.element(window)
        self.assertTrue(element.is_ancestor_of(self.element(button)))
        self.assertFalse(self.element(button).is_ancestor_of(element))

    def test_an_element_off_the_tree_is_nobody_s_descendant(self):
        window = self.node(name="Window")
        stranger = self.node(name="Elsewhere")
        self.assertFalse(self.element(window).is_ancestor_of(self.element(stranger)))


# -- through a session -------------------------------------------------------


class TestThroughASession(UiaTestCase):
    """The backend behind a real Session, which is how a caller reaches it.

    Everything above drives the backend directly. These wrap it in a Session,
    which is where an interface mismatch between Session, the backend protocol
    and `Element` would show up -- `_bind_session`, the widget finders, and the
    wrapper each finder hands back.

    Built with `Session(backend, environment)` rather than
    `connect(backend="uia")` on purpose: the registry is global state, and
    `test_backends.py` swaps it out to exercise composition, so a test that
    needed the registered factory would pass on its own and fail in a full run.
    """

    def session(self):
        """A Session wrapped around this test's fake-backed `uia` backend."""
        return pyguitest.Session(self.backend, pyguitest.detect())

    def test_a_widget_finder_hands_back_a_bound_element(self):
        self.automation.root.children.append(self.node(control_type=50000, name="Save"))
        gui = self.session()
        element = gui.button("Save")
        self.assertEqual(element.name, "Save")
        self.assertIs(element._session, gui)

    def test_a_finder_that_matches_nothing_raises_element_not_found(self):
        gui = self.session()
        with self.assertRaises(ElementNotFound):
            gui.button("Nowhere")

    def test_the_session_reports_what_the_backend_claims(self):
        gui = self.session()
        self.assertTrue(gui.supports(Capability.ELEMENT_TREE))
        self.assertFalse(gui.supports(Capability.POINTER_MOVE))

    def test_extents_and_the_root_element_reach_the_backend(self):
        self.automation.root.children.append(self.node(control_type=50000, name="Save"))
        gui = self.session()
        self.assertEqual(gui.root_element().node, self.automation.root)
        described = gui.element(role="push button", name="Save")
        described.node.CurrentBoundingRectangle = FakeRect(5, 6, 25, 26)
        self.assertEqual(gui.extents(described), (5, 6, 20, 20))

    def test_double_click_without_a_rectangle_says_so(self):
        # The element is the locator: no rectangle means no point to click, and
        # that is reported before any pointer capability is asked about.
        self.automation.root.children.append(self.node(control_type=50000, name="Save"))
        gui = self.session()
        with self.assertRaises(PyGUITestError) as caught:
            gui.button("Save").double_click()
        self.assertIn("no extents", str(caught.exception))

    def test_double_click_through_the_session_needs_the_pointer_backend(self):
        # On a real Windows session the pointer comes from `win32`, not from
        # here, so the refusal is the composition being honest about which half
        # does what -- and it is raised before anything is clicked.
        node = self.node(control_type=50000, name="Save")
        node.CurrentBoundingRectangle = FakeRect(10, 10, 110, 30)
        self.automation.root.children.append(node)
        gui = self.session()
        with self.assertRaises(CapabilityUnsupported) as caught:
            gui.button("Save").double_click()
        self.assertEqual(caught.exception.capability, Capability.POINTER_MOVE)


class TestContextDependentRoleReads(UiaTestCase):
    """A control type plus one more fact: dialogs, password fields, toggles."""

    def test_a_modal_window_is_a_dialog(self):
        node = self.node(
            control_type=50032,
            GetCurrentPropertyValue=lambda pid: pid == uia.UIA_WindowIsModalPropertyId,
        )
        self.assertEqual(self.element(node).role, "dialog")

    def test_a_32770_class_window_is_a_dialog_even_when_modeless(self):
        # The class of the Win32 common dialogs and of every DialogBox-created
        # window; a modeless find dialog is still a `dialog` on every other
        # backend, which is why the class counts without the modality.
        node = self.node(
            control_type=50032,
            CurrentClassName="#32770",
            GetCurrentPropertyValue=lambda pid: False,
        )
        self.assertEqual(self.element(node).role, "dialog")

    def test_an_ordinary_window_stays_a_window(self):
        node = self.node(control_type=50032, GetCurrentPropertyValue=lambda pid: False)
        self.assertEqual(self.element(node).role, "window")

    def test_a_window_that_refuses_the_modality_read_stays_a_window(self):
        # No answer is not evidence of a dialog -- `_property_value`'s default.
        node = self.node(control_type=50032)
        self.assertEqual(self.element(node).role, "window")

    def test_a_password_edit_is_password_text(self):
        node = self.node(control_type=50004, CurrentIsPassword=True)
        self.assertEqual(self.element(node).role, "password text")

    def test_an_ordinary_edit_stays_an_entry(self):
        node = self.node(control_type=50004, CurrentIsPassword=False)
        self.assertEqual(self.element(node).role, "entry")

    def test_a_button_publishing_toggle_is_a_toggle_button(self):
        node = self.node(
            control_type=50000,
            GetCurrentPropertyValue=lambda pid: (
                pid == uia.UIA_IsTogglePatternAvailablePropertyId
            ),
        )
        self.assertEqual(self.element(node).role, "toggle button")

    def test_an_invoke_only_button_stays_a_push_button(self):
        node = self.node(control_type=50000, GetCurrentPropertyValue=lambda pid: False)
        self.assertEqual(self.element(node).role, "push button")

    def test_a_menu_item_publishing_toggle_is_a_check_menu_item(self):
        # The WPF IsCheckable shape, measured: Toggle answers whether the
        # item is currently checked or not, so the role is stable.
        node = self.node(
            control_type=50011,
            GetCurrentPropertyValue=lambda pid: (
                pid == uia.UIA_IsTogglePatternAvailablePropertyId
            ),
        )
        self.assertEqual(self.element(node).role, "check menu item")

    def test_a_plain_menu_item_stays_a_menu_item(self):
        # Also the classic Win32 shape: the proxy exposes no Toggle even on
        # a checked or MFT_RADIOCHECK item, measured, so they land here.
        node = self.node(control_type=50011, GetCurrentPropertyValue=lambda pid: False)
        self.assertEqual(self.element(node).role, "menu item")

    def test_a_text_control_is_a_label_with_or_without_the_text_pattern(self):
        # Win32/WPF/WinForms captions publish no Text pattern; UWP TextBlock
        # captions all do (measured, twelve of twelve across the Settings
        # app) -- so the pattern cannot tell a caption from anything, and
        # every Text control is a label.
        plain = self.node(control_type=50020, GetCurrentPropertyValue=lambda pid: False)
        self.assertEqual(self.element(plain).role, "label")
        uwp = self.node(
            control_type=50020,
            # 30040 = IsTextPatternAvailable, the UWP caption shape.
            GetCurrentPropertyValue=lambda pid: pid == 30040,
        )
        self.assertEqual(self.element(uwp).role, "label")


class FakeUser32:
    """GetWindow/IsWindowEnabled over a dict-described desktop.

    `owners` maps HWND -> owner HWND (absent = unowned, as GetWindow answers
    0); `disabled` is the set of HWNDs IsWindowEnabled says no about.
    """

    def __init__(self, owners=None, disabled=()):
        self.owners = dict(owners or {})
        self.disabled = set(disabled)

    def GetWindow(self, hwnd, flag):
        return self.owners.get(hwnd, 0)

    def IsWindowEnabled(self, hwnd):
        return hwnd not in self.disabled


class TestHwndDialogSignals(UiaTestCase):
    """The reads below UIA: a disabled owner, or the dialog-frame style.

    Each case is one of the measured Windows 10 shapes -- the probe matrix
    that produced them lives in the role-audit log.
    """

    def world(self, owners=None, disabled=(), exstyles=None):
        lib = FakeUser32(owners, disabled)
        for target, value in (
            ("user32", lambda: lib),
            ("get_window_ex_style", lambda hwnd: (exstyles or {}).get(hwnd, 0)),
        ):
            patcher = mock.patch.object(uia._winapi, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def window_node(self, hwnd, modal=False):
        return self.node(
            control_type=50032,
            GetCurrentPropertyValue=lambda pid: (
                hwnd
                if pid == uia.UIA_NativeWindowHandlePropertyId
                else bool(modal)
                if pid == uia.UIA_WindowIsModalPropertyId
                else False
            ),
        )

    def test_a_window_whose_owner_is_disabled_is_a_dialog(self):
        # The real-world WPF/WinForms ShowDialog shape: owner disabled, the
        # modal itself enabled, nothing said through UIA.
        self.world(owners={0x50: 0x10}, disabled={0x10})
        self.assertEqual(self.element(self.window_node(0x50)).role, "dialog")

    def test_an_ownerless_managed_modal_stays_a_window(self):
        # Measured: ShowDialog with no owner disables nothing -- owner 0, no
        # frame bit, generic class -- so no API anywhere can call it a
        # dialog, and claiming one would be a guess.
        self.world()
        self.assertEqual(self.element(self.window_node(0x50)).role, "window")

    def test_an_owned_window_whose_owner_is_enabled_is_not_a_dialog(self):
        self.world(owners={0x50: 0x10})
        self.assertEqual(self.element(self.window_node(0x50)).role, "window")

    def test_a_disabled_candidate_is_not_the_modal(self):
        # During a modal only the modal is enabled; a sibling that is itself
        # disabled must not borrow the owner's state as evidence.
        self.world(owners={0x50: 0x10, 0x60: 0x10}, disabled={0x10, 0x60})
        self.assertEqual(self.element(self.window_node(0x60)).role, "window")

    def test_a_tool_window_is_never_a_dialog(self):
        # A palette owned by the same disabled owner is not a dialog.
        self.world(
            owners={0x70: 0x10},
            disabled={0x10},
            exstyles={0x70: uia._winapi.WS_EX_TOOLWINDOW},
        )
        self.assertEqual(self.element(self.window_node(0x70)).role, "window")

    def test_the_dialog_frame_style_is_a_dialog_on_its_own(self):
        # A MessageBox wears WS_EX_DLGMODALFRAME (measured, 0x10101) --
        # ownership not required.
        self.world(exstyles={0x80: uia._winapi.WS_EX_DLGMODALFRAME})
        self.assertEqual(self.element(self.window_node(0x80)).role, "dialog")

    def test_no_user32_means_no_evidence_not_no_dialog(self):
        # Off Windows the HWND reads cannot be asked; the class and IsModal
        # routes above this one still stand on their own.
        patcher = mock.patch.object(uia._winapi, "user32", lambda: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(self.element(self.window_node(0x50)).role, "window")
        modal = self.window_node(0x50, modal=True)
        self.assertEqual(self.element(modal).role, "dialog")

    def test_a_zero_handle_is_not_asked_about(self):
        self.world(owners={0: 0x10}, disabled={0x10})
        self.assertEqual(self.element(self.window_node(0)).role, "window")


class TestContextDependentRoleSearches(UiaTestCase):
    """Both directions of each refinement, through `find_elements`.

    The widened control-type visit is what lets a dialog search see windows
    at all; the predicate's re-check is what keeps the plain ones out -- and
    keeps the refined ones out of a search for the plain role, matching what
    at-spi reports for the same widgets.
    """

    def test_a_dialog_search_finds_the_modal_and_not_the_plain_window(self):
        modal = self.node(
            control_type=50032,
            GetCurrentPropertyValue=lambda pid: pid == uia.UIA_WindowIsModalPropertyId,
        )
        plain = self.node(control_type=50032, GetCurrentPropertyValue=lambda pid: False)
        self.automation.root.children.extend([modal, plain])
        found = self.backend.find_elements(role="dialog")
        self.assertEqual([element.node for element in found], [modal])

    def test_a_window_search_rejects_the_modal(self):
        modal = self.node(
            control_type=50032,
            GetCurrentPropertyValue=lambda pid: pid == uia.UIA_WindowIsModalPropertyId,
        )
        plain = self.node(control_type=50032, GetCurrentPropertyValue=lambda pid: False)
        self.automation.root.children.extend([modal, plain])
        found = self.backend.find_elements(role="window")
        self.assertEqual([element.node for element in found], [plain])

    def test_a_password_text_search_finds_only_the_password_edit(self):
        secret = self.node(control_type=50004, CurrentIsPassword=True)
        plain = self.node(control_type=50004, CurrentIsPassword=False)
        self.automation.root.children.extend([secret, plain])
        found = self.backend.find_elements(role="password text")
        self.assertEqual([element.node for element in found], [secret])

    def test_an_entry_search_rejects_the_password_edit(self):
        secret = self.node(control_type=50004, CurrentIsPassword=True)
        plain = self.node(control_type=50004, CurrentIsPassword=False)
        self.automation.root.children.extend([secret, plain])
        found = self.backend.find_elements(role="entry")
        self.assertEqual([element.node for element in found], [plain])

    def test_a_toggle_button_search_finds_only_the_toggling_button(self):
        toggling = self.node(
            control_type=50000,
            GetCurrentPropertyValue=lambda pid: (
                pid == uia.UIA_IsTogglePatternAvailablePropertyId
            ),
        )
        plain = self.node(control_type=50000, GetCurrentPropertyValue=lambda pid: False)
        self.automation.root.children.extend([toggling, plain])
        found = self.backend.find_elements(role="toggle button")
        self.assertEqual([element.node for element in found], [toggling])

    def test_an_owner_disabled_managed_modal_is_found_as_a_dialog(self):
        # The WPF/WinForms case end to end: UIA says nothing (IsModal False,
        # not #32770), the HWND does -- see TestHwndDialogSignals for the
        # signal itself; this pins that the search route consults it.
        lib = FakeUser32(owners={0x50: 0x10}, disabled={0x10})
        for target, value in (
            ("user32", lambda: lib),
            ("get_window_ex_style", lambda hwnd: 0),
        ):
            patcher = mock.patch.object(uia._winapi, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        modal = self.node(
            control_type=50032,
            GetCurrentPropertyValue=lambda pid: (
                0x50 if pid == uia.UIA_NativeWindowHandlePropertyId else False
            ),
        )
        self.automation.root.children.append(modal)
        found = self.backend.find_elements(role="dialog")
        self.assertEqual([element.node for element in found], [modal])
        self.assertEqual(self.backend.find_elements(role="window"), [])

    def test_both_push_button_spellings_reject_the_toggling_button(self):
        toggling = self.node(
            control_type=50000,
            GetCurrentPropertyValue=lambda pid: (
                pid == uia.UIA_IsTogglePatternAvailablePropertyId
            ),
        )
        plain = self.node(control_type=50000, GetCurrentPropertyValue=lambda pid: False)
        self.automation.root.children.extend([toggling, plain])
        for spelling in ("push button", "button"):
            with self.subTest(role=spelling):
                found = self.backend.find_elements(role=spelling)
                self.assertEqual([element.node for element in found], [plain])

    def test_a_check_menu_item_search_finds_only_the_checkable_item(self):
        checkable = self.node(
            control_type=50011,
            GetCurrentPropertyValue=lambda pid: (
                pid == uia.UIA_IsTogglePatternAvailablePropertyId
            ),
        )
        plain = self.node(control_type=50011, GetCurrentPropertyValue=lambda pid: False)
        self.automation.root.children.extend([checkable, plain])
        found = self.backend.find_elements(role="check menu item")
        self.assertEqual([element.node for element in found], [checkable])

    def test_a_menu_item_search_rejects_the_checkable_item(self):
        checkable = self.node(
            control_type=50011,
            GetCurrentPropertyValue=lambda pid: (
                pid == uia.UIA_IsTogglePatternAvailablePropertyId
            ),
        )
        plain = self.node(control_type=50011, GetCurrentPropertyValue=lambda pid: False)
        self.automation.root.children.extend([checkable, plain])
        found = self.backend.find_elements(role="menu item")
        self.assertEqual([element.node for element in found], [plain])

    def test_a_label_search_finds_every_caption_and_a_text_search_nothing(self):
        plain = self.node(control_type=50020, GetCurrentPropertyValue=lambda pid: False)
        uwp = self.node(
            control_type=50020,
            GetCurrentPropertyValue=lambda pid: pid == 30040,
        )
        self.automation.root.children.extend([plain, uwp])
        labels = self.backend.find_elements(role="label")
        self.assertEqual([element.node for element in labels], [plain, uwp])
        self.assertEqual(self.backend.find_elements(role="text"), [])


if __name__ == "__main__":
    unittest.main()
