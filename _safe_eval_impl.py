

class SafeEval:
    """安全求值：不调用内置 eval（平台沙箱禁用），改为自己解释 AST。

    只允许比较/逻辑/算术/名称/常量，杜绝任意代码执行；
    与原 core/rules.py 的 SafeEval 语义一致，差别仅在于用解释器而非 eval()。
    """

    _ALLOWED = (ast.Expression, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare,
                ast.And, ast.Or, ast.Not, ast.Constant, ast.Name, ast.Load,
                ast.List, ast.Tuple, ast.Dict, ast.IfExp,
                ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.USub, ast.UAdd,
                ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
                ast.In, ast.NotIn, ast.Is, ast.IsNot)

    def __init__(self, names: dict):
        self.names = names

    def ev(self, expr: str):
        tree = ast.parse(expr, mode="eval")
        for node in ast.walk(tree):
            if not isinstance(node, self._ALLOWED):
                raise ValueError("不允许的语法: %s" % type(node).__name__)
            if isinstance(node, ast.Name) and node.id not in self.names:
                raise ValueError("未知变量: %s" % node.id)
        return self._node(tree.body)

    def _node(self, n):
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            return self.names[n.id]
        if isinstance(n, ast.BoolOp):
            vals = [self._node(v) for v in n.values]
            if isinstance(n.op, ast.And):
                out = True
                for v in vals:
                    if not v:
                        return v
                    out = v
                return out
            for v in vals:
                if v:
                    return v
            return vals[-1] if vals else False
        if isinstance(n, ast.UnaryOp):
            v = self._node(n.operand)
            if isinstance(n.op, ast.Not):
                return not v
            if isinstance(n.op, ast.USub):
                return -v
            return +v
        if isinstance(n, ast.BinOp):
            a, b = self._node(n.left), self._node(n.right)
            if isinstance(n.op, ast.Add):
                return a + b
            if isinstance(n.op, ast.Sub):
                return a - b
            if isinstance(n.op, ast.Mult):
                return a * b
            if isinstance(n.op, ast.Div):
                return a / b
            return a % b
        if isinstance(n, ast.Compare):
            left = self._node(n.left)
            for op, comp in zip(n.ops, n.comparators):
                right = self._node(comp)
                if isinstance(op, ast.Eq):
                    ok = left == right
                elif isinstance(op, ast.NotEq):
                    ok = left != right
                elif isinstance(op, ast.Lt):
                    ok = left < right
                elif isinstance(op, ast.LtE):
                    ok = left <= right
                elif isinstance(op, ast.Gt):
                    ok = left > right
                elif isinstance(op, ast.GtE):
                    ok = left >= right
                elif isinstance(op, ast.In):
                    ok = left in right
                elif isinstance(op, ast.NotIn):
                    ok = left not in right
                elif isinstance(op, ast.Is):
                    ok = left is right
                else:
                    ok = left is not right
                if not ok:
                    return False
                left = right
            return True
        if isinstance(n, ast.IfExp):
            return self._node(n.body) if self._node(n.test) else self._node(n.orelse)
        if isinstance(n, ast.List):
            return [self._node(e) for e in n.elts]
        if isinstance(n, ast.Tuple):
            return tuple(self._node(e) for e in n.elts)
        if isinstance(n, ast.Dict):
            return {self._node(k): self._node(v) for k, v in zip(n.keys, n.values)}
        raise ValueError("不支持的节点: %s" % type(n).__name__)
