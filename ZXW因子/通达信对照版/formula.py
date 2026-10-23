"""独立通达信原式解析与 Python 参考计算；不导入旧信号实现。"""
from __future__ import annotations

import ctypes
import hashlib
import json
import re
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
PREFIX = "（通达信）-"
OUTPUTS = ["MAC总", "K线底", "集中总", "筹码峰", "均线类", "E", "K", "A", "B", "I", "R",
           "强底", "超强底", "五日内六级"]
TOKEN = re.compile(r"\s*(>=|<=|<>|&&|[A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*|\d+(?:\.\d+)?|[()+*/<>=,\-])")
PRECEDENCE = {"OR": 1, "AND": 2, "&&": 2, "=": 3, "<>": 3, ">": 3, "<": 3, ">=": 3, "<=": 3,
              "+": 4, "-": 4, "*": 5, "/": 5}
OPS = {"+":"add", "-":"sub", "*":"mul", "/":"div", ">":"gt", "<":"lt", ">=":"ge",
       "<=":"le", "=":"eq", "<>":"ne", "AND":"land", "&&":"land", "OR":"lor"}
ARITY = {"IF":3,"REF":2,"REFX":2,"HHV":2,"LLV":2,"HHVBARS":2,"LLVBARS":2,"MA":2,"STD":2,
         "SUM":2,"COUNT":2,"EVERY":2,"EMA":2,"SMA":3,"BARSLAST":1,"BARSCOUNT":1,
         "LOWRANGE":1,"TOPRANGE":1,"MAX":2,"MIN":2,"CROSS":2,"BETWEEN":3,"NOT":1,
         "COST":1,"FINDHIGH":4}
ALIASES={"OPEN":"O","HIGH":"H","LOW":"L","CLOSE":"C","VOL":"V","VOLUME":"V"}


class Program:
    """Only the pasted formula syntax is accepted; no eval/exec of input text."""
    def __init__(self, source=None):
        self.source = source if source is not None else (HERE/"原始公式.tdx").read_text(encoding="utf-8")
        self.nodes=[]
        self.names={}
        self.inputs={}
        for name in ("O","H","L","C","V"):
            self.names[name]=self.node("input",name)
            self.inputs[name]=self.names[name]
        self.names["DRAWNULL"]=self.node("number",float("nan"))
        stripped=re.sub(r"\{[^}]*\}","",self.source)
        for stmt in stripped.split(";"):
            stmt=stmt.strip()
            if not stmt:
                continue
            m=re.match(r"^([\w\u4e00-\u9fff]+)\s*:(?:=)?\s*(.*)$",stmt,re.S)
            if not m:
                raise ValueError(f"Unsupported statement: {stmt}")
            name,expr=m.groups()
            if name in self.names:
                raise ValueError(f"Duplicate variable: {name}")
            expr=re.sub(r",COLOR[A-Z]+$","",expr.strip())
            self.tokens=[]
            pos=0
            while pos<len(expr):
                match=TOKEN.match(expr,pos)
                if not match:
                    raise ValueError(f"Unexpected token in {name}: {expr[pos:]}")
                self.tokens.append(match.group(1)); pos=match.end()
            self.pos=0
            self.names[name]=self.expression()
            if self.pos!=len(self.tokens):
                raise ValueError(f"Unconsumed tokens in {name}: {self.tokens[self.pos:]}")
        # Additional ablation output only; original formula output stays exact.
        if all(k in self.names for k in ["E","K","B","I","R","C"]):
            z=self.node("ge",self.node("BARSCOUNT",self.names["C"]),self.node("number",250.))
            for k in ["E","K","B","I","R"]:
                z=self.node("land",z,self.names[k])
            self.names["五日内六级（去掉集中总）"]=self.node("ge",self.node("HHV",z,self.node("number",5.)),self.node("number",1.))
        self.costs=sorted(self.inputs.keys()-{"O","H","L","C","V"}, key=lambda s:int(s[4:]))
        self.input_order=["O","H","L","C","V"]+self.costs

    def node(self,op,*args):
        self.nodes.append((op,args))
        return len(self.nodes)-1

    def expression(self,minimum=0):
        token=self.take()
        if token=="(":
            left=self.expression(); self.expect(")")
        elif token=="-":
            left=self.node("neg",self.expression(6))
        elif re.fullmatch(r"\d+(?:\.\d+)?",token):
            left=self.node("number",float(token))
        elif self.peek()=="(":
            self.take()
            args=[]
            if self.peek()!=")":
                while True:
                    args.append(self.expression())
                    if self.peek()!=",":break
                    self.take()
            self.expect(")")
            if token not in ARITY or len(args)!=ARITY[token]:
                raise ValueError(f"Unsupported function/arity {token}/{len(args)}")
            if token=="COST":
                op,vals=self.nodes[args[0]]
                if op!="number" or vals[0]!=int(vals[0]) or not 1<=vals[0]<=99:
                    raise ValueError("COST requires fixed percentile 1..99")
                name=f"cost{int(vals[0])}"
                if name not in self.inputs:self.inputs[name]=self.node("input",name)
                left=self.inputs[name]
            else:
                left=self.node(token,*args)
        else:
            token=ALIASES.get(token,token)
            if token not in self.names:raise ValueError(f"Unknown variable {token}")
            left=self.names[token]
        while self.peek() in PRECEDENCE and PRECEDENCE[self.peek()]>=minimum:
            operator=self.take(); right=self.expression(PRECEDENCE[operator]+1)
            def is_drawnull(node):
                op,vals=self.nodes[node]
                return op=="number" and np.isnan(vals[0])
            if operator=="=" and (is_drawnull(left) or is_drawnull(right)):
                left=self.node("ISNULL",right if is_drawnull(left) else left)
            else:
                left=self.node(OPS[operator],left,right)
        return left

    def peek(self):
        return self.tokens[self.pos] if self.pos<len(self.tokens) else None

    def take(self):
        t=self.peek()
        if t is None:raise ValueError("Unexpected end of expression")
        self.pos+=1
        return t

    def expect(self,t):
        if self.take()!=t:raise ValueError(f"Expected {t}")

    def prepare(self, inputs):
        missing=set(self.input_order)-inputs.keys()
        if missing:raise ValueError(f"Missing inputs: {sorted(missing)}")
        data={k:np.ascontiguousarray(inputs[k],dtype=np.float64) for k in self.input_order}
        lengths={len(a) for a in data.values()}
        if len(lengths)!=1 or any(a.ndim!=1 for a in data.values()):
            raise ValueError("Inputs must be equal-length one-dimensional arrays")
        n=len(data["C"])
        for k in ["O","H","L","C"]:
            if not np.all(np.isfinite(data[k]) & (data[k]>0)):
                raise ValueError("Compact valid OHLC bars first; missing/invalid prices are not zero signals")
        if np.any(data["H"]<np.maximum(data["O"],data["C"])) or np.any(data["L"]>np.minimum(data["O"],data["C"])):
            raise ValueError("OHLC bounds invalid")
        if not np.all(np.isfinite(data["V"]) & (data["V"]>=0)):
            raise ValueError("Invalid volume")
        return data,n

    def python(self,inputs,names=None):
        data,n=self.prepare(inputs)
        values=[]
        for op,args in self.nodes:
            if op=="input":v=data[args[0]]
            elif op=="number":v=np.full(n,args[0])
            else:v=reference(op,[values[i] for i in args])
            values.append(np.asarray(v,dtype=float))
        return {name:values[self.names[name]] for name in (names or self.names.keys())}

    def generate(self,names):
        lines=['#include "native_runtime.hpp"',
               'extern "C" __declspec(dllexport) int calculate(int n, const double* in, double* out) {',
               'try { if(n<0) return 2;']
        for i,(op,args) in enumerate(self.nodes):
            if op=="input":
                col=self.input_order.index(args[0]); rhs=f"Vec(in+size_t({col})*n,in+size_t({col+1})*n)"
            elif op=="number":
                rhs=f"Vec(n,{'NAN' if np.isnan(args[0]) else repr(args[0])})"
            else:rhs=f'calc("{op}",{{'+",".join(f"&v{a}" for a in args)+"})"
            lines.append(f"auto v{i} = {rhs};")
        for j,name in enumerate(names):
            lines.append(f"std::copy(v{self.names[name]}.begin(),v{self.names[name]}.end(),out+size_t({j})*n);")
        lines+=["return 0; } catch(...) {return 1;} }"]
        return "\n".join(lines)

    def native(self,build_dir,names=None):
        names=list(names or self.names.keys())
        build_dir=Path(build_dir).resolve(); build_dir.mkdir(parents=True,exist_ok=True)
        runtime=HERE/"native_runtime.hpp"
        source=self.generate(names)
        tag=hashlib.sha256(source.encode()+runtime.read_bytes()).hexdigest()[:16]
        cpp=build_dir/f"tdx_{tag}.cpp"; dll=cpp.with_suffix(".dll")
        if not dll.exists():
            cpp.write_text(source,encoding="utf-8")
            (build_dir/runtime.name).write_bytes(runtime.read_bytes())
            vswhere=Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
            install=subprocess.check_output([str(vswhere),"-latest","-products","*","-property","installationPath"],text=True).strip()
            vcvars=Path(install)/"VC/Auxiliary/Build/vcvars64.bat"
            if not vcvars.exists():raise RuntimeError("MSVC x64 environment unavailable")
            build=build_dir/"compile.cmd"
            build.write_text(f'@echo off\ncall "{vcvars}" >nul\nif errorlevel 1 exit /b 1\ncl /nologo /O2 /EHsc /std:c++17 /fp:precise /utf-8 /LD "{cpp.name}" /link /OUT:"{dll.name}"\n',encoding="utf-8")
            result=subprocess.run(["cmd.exe","/d","/c",str(build)],cwd=build_dir,capture_output=True)
            (build_dir/"compile.log").write_bytes(result.stdout+result.stderr)
            if result.returncode:raise RuntimeError(f"C++ compilation failed: {build_dir/'compile.log'}")
        library=ctypes.CDLL(str(dll))
        fn=library.calculate
        pointer=ctypes.POINTER(ctypes.c_double)
        fn.argtypes=[ctypes.c_int,pointer,pointer];fn.restype=ctypes.c_int
        def run(inputs):
            data,n=self.prepare(inputs)
            packed=np.ascontiguousarray([data[k] for k in self.input_order])
            result=np.empty((len(names),n),dtype=float)
            status=fn(n,packed.ctypes.data_as(pointer),result.ctypes.data_as(pointer))
            if status:raise RuntimeError(f"Native evaluation failed {status}")
            return dict(zip(names,result))
        run.library=library
        run.dll=str(dll)
        return run


def truth(x):
    return np.isfinite(x)&(x!=0)


def reference(op,a):
    """Deliberately simple independent NumPy/Pandas scalar/window oracle."""
    x=a[0]; n=len(x)
    if n==0:return np.empty(0)
    if op=="neg":return -x
    if op=="ISNULL":return np.isnan(x)
    if op=="NOT":return ~truth(x)
    if op in {"add","sub","mul","div","gt","lt","ge","le","eq","ne","land","lor","MAX","MIN"}:
        y=a[1]
        with np.errstate(all="ignore"):
            if op=="add":return x+y
            if op=="sub":return x-y
            if op=="mul":return x*y
            if op=="div":return np.divide(x,y,out=np.full(n,np.nan),where=y!=0)
            if op=="gt":return x>y
            if op=="lt":return x<y
            if op=="ge":return x>=y
            if op=="le":return x<=y
            if op=="eq":return x==y
            if op=="ne":return x!=y
            if op=="land":return truth(x)&truth(y)
            if op=="lor":return truth(x)|truth(y)
            if op=="MAX":return np.maximum(x,y)
            if op=="MIN":return np.minimum(x,y)
    if op=="IF":return np.where(truth(x),a[1],a[2])
    if op=="BETWEEN":return (x>=a[1])&(x<=a[2])
    if op=="CROSS":
        gt=truth(x>a[1])
        return gt & np.r_[False,~gt[:-1]]
    if op=="BARSCOUNT":return np.cumsum(np.isfinite(x))
    out=np.full(n,np.nan)
    if op in {"EMA","SMA"}:
        alpha=2/(a[1][0]+1) if op=="EMA" else a[2][0]/a[1][0]
        return pd.Series(x).ewm(alpha=alpha,adjust=False,ignore_na=True).mean().to_numpy()
    if op=="BARSLAST":
        age=0
        for i in range(n):
            age=0 if truth(x[i]) else age+1
            out[i]=age
        return out
    if op in {"LOWRANGE","TOPRANGE"}:
        for i in range(n):
            j=i-1
            while j>=0 and np.isfinite(x[j]) and (x[j]>x[i] if op=="LOWRANGE" else x[j]<x[i]):j-=1
            out[i]=i-1-j
        return out
    if op in {"REF","REFX"}:
        for i in range(n):
            if not np.isfinite(a[1][i]) or a[1][i]<0:continue
            j=i+int(a[1][i])*(1 if op=="REFX" else -1)
            if 0<=j<n:out[i]=x[j]
        return out
    if op=="FINDHIGH":
        if not np.all(a[1]==0) or not np.all(a[3]==1):raise ValueError("Only FINDHIGH(X,0,N,1) is supported")
        return reference("HHV",[x,a[2]])
    if op not in {"HHV","LLV","HHVBARS","LLVBARS","MA","STD","SUM","COUNT","EVERY"}:
        raise ValueError(op)
    for i in range(n):
        if not np.isfinite(a[1][i]) or a[1][i]<0:continue
        w=int(a[1][i]); start=0 if w==0 else max(0,i-w+1)
        segment=x[start:i+1]
        if op in {"MA","STD"} and (w<=0 or len(segment)<w):continue
        if not np.isfinite(segment).all():continue
        if op=="HHV":out[i]=np.max(segment)
        elif op=="LLV":out[i]=np.min(segment)
        elif op=="HHVBARS":out[i]=np.argmax(segment[::-1])
        elif op=="LLVBARS":out[i]=np.argmin(segment[::-1])
        elif op in {"MA","STD","SUM"}:
            # Explicit left-to-right float64 reduction matches /fp:precise C++.
            # np.sum uses pairwise reductions; tiny differences flip >= at flat MAs.
            total=sum(float(v) for v in segment)
            mean=float(segment[0]) if np.all(segment==segment[0]) else total/len(segment)
            if op=="MA":out[i]=mean
            elif op=="SUM":out[i]=total
            else:out[i]=(sum((float(v)-mean)**2 for v in segment)/len(segment))**0.5
        elif op=="COUNT":out[i]=np.count_nonzero(segment)
        elif op=="EVERY":out[i]=bool(np.all(truth(segment)))
    return out
