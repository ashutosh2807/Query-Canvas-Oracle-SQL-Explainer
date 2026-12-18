import os
import re
from dotenv import load_dotenv

load_dotenv()

TEMPLATE_PATH = os.getenv("TEMPLATE_PATH", "templates")
STATIC_PATH = os.getenv("STATIC_PATH", "static")

_TEMPLATE_CACHE = {}


# =========================================================
# TOKENIZER
# =========================================================

TOKEN_REGEX = re.compile(r"({{.*?}}|{%.*?%})", re.DOTALL)


def tokenize(template_string):
    tokens = []
    parts = TOKEN_REGEX.split(template_string)

    for part in parts:
        if not part:
            continue

        if part.startswith("{{"):
            tokens.append(("VAR", part[2:-2].strip()))
        elif part.startswith("{%"):
            tokens.append(("TAG", part[2:-2].strip()))
        else:
            tokens.append(("TEXT", part))

    return tokens


# =========================================================
# SAFE VARIABLE RESOLUTION
# =========================================================

def resolve_variable(expr, context):
    parts = expr.split(".")
    value = context.get(parts[0], "")

    for part in parts[1:]:
        if isinstance(value, dict):
            value = value.get(part, "")
        else:
            value = getattr(value, part, "")

    return value


def safe_eval(expr, context):
    try:
        return eval(expr, {"__builtins__": {}}, context)
    except Exception:
        return False


# =========================================================
# AST NODES
# =========================================================

class Node:
    def render(self, context, blocks, request):
        return ""


class TextNode(Node):
    def __init__(self, text):
        self.text = text

    def render(self, context, blocks, request):
        return self.text


class VariableNode(Node):
    def __init__(self, expr):
        self.expr = expr

    def render(self, context, blocks, request):
        return str(resolve_variable(self.expr, context))


class StaticNode(Node):
    def __init__(self, file_name):
        self.file_name = file_name

    def render(self, context, blocks, request):
        return f"/{STATIC_PATH}/{self.file_name}"


class BlockNode(Node):
    def __init__(self, name):
        self.name = name
        self.children = []

    def render(self, context, blocks, request):
        if self.name in blocks:
            return "".join(
                node.render(context, blocks, request)
                for node in blocks[self.name].children
            )
        return "".join(
            node.render(context, blocks, request)
            for node in self.children
        )


class IncludeNode(Node):
    def __init__(self, template_name):
        self.template_name = template_name

    def render(self, context, blocks, request):
        template = get_template(self.template_name)
        return template._render(context, request=request)


class IfNode(Node):
    def __init__(self, condition):
        self.condition = condition
        self.true_nodes = []
        self.false_nodes = []

    def render(self, context, blocks, request):
        result = safe_eval(self.condition, context)
        nodes = self.true_nodes if result else self.false_nodes
        return "".join(
            node.render(context, blocks, request)
            for node in nodes
        )


class ForNode(Node):
    def __init__(self, var_name, iterable_name):
        self.var_name = var_name
        self.iterable_name = iterable_name
        self.children = []

    def render(self, context, blocks, request):
        iterable = context.get(self.iterable_name, [])
        output = ""

        for item in iterable:
            local_context = context.copy()
            local_context[self.var_name] = item
            for node in self.children:
                output += node.render(local_context, blocks, request)

        return output


# =========================================================
# PARSER
# =========================================================

class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0
        self.blocks = {}
        self.extends = None

    def parse(self):
        nodes = []

        while self.pos < len(self.tokens):
            token_type, value = self.tokens[self.pos]

            if token_type == "TEXT":
                nodes.append(TextNode(value))
                self.pos += 1

            elif token_type == "VAR":
                nodes.append(VariableNode(value))
                self.pos += 1

            elif token_type == "TAG":

                if value.startswith("block"):
                    nodes.append(self.parse_block())

                elif value.startswith("extends"):
                    self.extends = value.split()[1].strip("'\"")
                    self.pos += 1

                elif value.startswith("include"):
                    name = value.split()[1].strip("'\"")
                    nodes.append(IncludeNode(name))
                    self.pos += 1

                elif value.startswith("static"):
                    name = value.split()[1].strip("'\"")
                    nodes.append(StaticNode(name))
                    self.pos += 1

                elif value.startswith("load"):
                    self.pos += 1  # ignore

                elif value.startswith("if"):
                    nodes.append(self.parse_if())

                elif value.startswith("for"):
                    nodes.append(self.parse_for())

                else:
                    self.pos += 1
            else:
                self.pos += 1

        return nodes

    def parse_block(self):
        block_name = self.tokens[self.pos][1].split()[1]
        block_node = BlockNode(block_name)
        self.blocks[block_name] = block_node
        self.pos += 1

        while self.pos < len(self.tokens):
            token_type, value = self.tokens[self.pos]
            if token_type == "TAG" and value == "endblock":
                self.pos += 1
                break
            block_node.children.append(self.parse_single())

        return block_node

    def parse_if(self):
        condition = self.tokens[self.pos][1][3:].strip()
        node = IfNode(condition)
        self.pos += 1

        while self.pos < len(self.tokens):
            token_type, value = self.tokens[self.pos]

            if token_type == "TAG" and value == "endif":
                self.pos += 1
                break

            elif token_type == "TAG" and value == "else":
                self.pos += 1
                while self.pos < len(self.tokens):
                    token_type, value = self.tokens[self.pos]
                    if token_type == "TAG" and value == "endif":
                        break
                    node.false_nodes.append(self.parse_single())
                continue

            node.true_nodes.append(self.parse_single())

        return node

    def parse_for(self):
        parts = self.tokens[self.pos][1].split()
        var_name = parts[1]
        iterable_name = parts[3]

        node = ForNode(var_name, iterable_name)
        self.pos += 1

        while self.pos < len(self.tokens):
            token_type, value = self.tokens[self.pos]
            if token_type == "TAG" and value == "endfor":
                self.pos += 1
                break
            node.children.append(self.parse_single())

        return node

    def parse_single(self):
        token_type, value = self.tokens[self.pos]

        if token_type == "TEXT":
            self.pos += 1
            return TextNode(value)

        if token_type == "VAR":
            self.pos += 1
            return VariableNode(value)

        if token_type == "TAG":
            if value.startswith("if"):
                return self.parse_if()
            if value.startswith("for"):
                return self.parse_for()
            if value.startswith("static"):
                name = value.split(maxsplit=1)[1].strip("'\"")
                self.pos += 1
                return StaticNode(name)

        self.pos += 1
        return TextNode("")


# =========================================================
# TEMPLATE CLASS
# =========================================================

class Template:
    def __init__(self, name):
        self.name = name
        self.path = os.path.join(TEMPLATE_PATH, name)
        self.mtime = os.path.getmtime(self.path)

        with open(self.path, "r", encoding="utf-8") as f:
            self.source = f.read()

        parser = Parser(tokenize(self.source))
        self.nodes = parser.parse()
        self.blocks = parser.blocks
        self.extends = parser.extends

    def _render(self, context, request=None, child_blocks=None):
        from core.csrf import get_csrf_token
        from core.messages import get_messages

        context = context.copy()

        if request:
            context["csrf_token"] = get_csrf_token(request)
            context["messages"] = get_messages(request)
            context["user"] = request.user

        blocks = child_blocks or self.blocks

        return "".join(
            node.render(context, blocks, request)
            for node in self.nodes
        )

    def render(self, context=None, request=None):
        context = context or {}

        if self.extends:
            parent_template = get_template(self.extends)
            return parent_template._render(
                context,
                request=request,
                child_blocks=self.blocks
            )

        return self._render(context, request=request)


# =========================================================
# CACHE WITH INVALIDATION
# =========================================================

def get_template(name):
    path = os.path.join(TEMPLATE_PATH, name)

    if name in _TEMPLATE_CACHE:
        cached = _TEMPLATE_CACHE[name]
        if os.path.getmtime(path) == cached.mtime:
            return cached

    template = Template(name)
    _TEMPLATE_CACHE[name] = template
    return template


def render(template_name, context=None, request=None):
    template = get_template(template_name)
    return template.render(context, request=request)
