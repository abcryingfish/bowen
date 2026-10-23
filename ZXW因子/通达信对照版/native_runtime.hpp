// Independent vector primitives. Generated Python AST lowers to these C++ calls.
#pragma once
#include <algorithm>
#include <cmath>
#include <initializer_list>
#include <stdexcept>
#include <string>
#include <vector>
using Vec=std::vector<double>;
inline bool yes(double v){return std::isfinite(v)&&v!=0;}
inline Vec calc(const std::string& op,std::initializer_list<const Vec*> input){
    std::vector<const Vec*> a(input); const auto& x=*a[0]; int n=int(x.size());
    Vec out(n,NAN);
    auto at=[&](int k,int i){return (*a[k])[i];};
    double prev=NAN; int age=0;
    for(int i=0;i<n;++i){
        double u=x[i], v=a.size()>1?at(1,i):NAN;
        if(op=="add")out[i]=u+v;
        else if(op=="sub")out[i]=u-v;
        else if(op=="mul")out[i]=u*v;
        else if(op=="div")out[i]=v==0?NAN:u/v;
        else if(op=="neg")out[i]=-u;
        else if(op=="ISNULL")out[i]=std::isnan(u);
        else if(op=="gt")out[i]=u>v;
        else if(op=="lt")out[i]=u<v;
        else if(op=="ge")out[i]=u>=v;
        else if(op=="le")out[i]=u<=v;
        else if(op=="eq")out[i]=u==v;
        else if(op=="ne")out[i]=u!=v;
        else if(op=="land")out[i]=yes(u)&&yes(v);
        else if(op=="lor")out[i]=yes(u)||yes(v);
        else if(op=="NOT")out[i]=!yes(u);
        else if(op=="MAX")out[i]=std::isnan(u)||std::isnan(v)?NAN:std::max(u,v);
        else if(op=="MIN")out[i]=std::isnan(u)||std::isnan(v)?NAN:std::min(u,v);
        else if(op=="IF")out[i]=yes(u)?v:at(2,i);
        else if(op=="BETWEEN")out[i]=u>=v&&u<=at(2,i);
        else if(op=="CROSS")out[i]=i>0&&(u>v)&&!(x[i-1]>at(1,i-1));
        else if(op=="BARSCOUNT"){if(std::isfinite(u))++age;out[i]=age;}
        else if(op=="BARSLAST"){age=yes(u)?0:age+1;out[i]=age;}
        else if(op=="EMA"||op=="SMA"){
            double alpha=op=="EMA"?2/(v+1):at(2,i)/v;
            if(std::isfinite(u))prev=std::isfinite(prev)?alpha*u+(1-alpha)*prev:u;
            out[i]=prev;
        }else if(op=="LOWRANGE"||op=="TOPRANGE"){
            int j=i-1;
            while(j>=0&&std::isfinite(x[j])&&(op=="LOWRANGE"?x[j]>u:x[j]<u))--j;
            out[i]=i-j-1;
        }else if(op=="REF"||op=="REFX"){
            if(!std::isfinite(v)||v<0||v>2147480000.)continue;
            int j=i+(op=="REFX"?1:-1)*int(v);
            if(j>=0&&j<n)out[i]=x[j];
        }else{
            double period=v;
            if(op=="FINDHIGH"){
                if(v!=0||at(3,i)!=1)throw std::runtime_error("FINDHIGH scope");
                period=at(2,i);
            }
            if(!std::isfinite(period)||period<0||period>2147480000.)continue;
            int w=int(period),start=w==0?0:std::max(0,i-w+1),count=i-start+1;
            if((op=="MA"||op=="STD")&&(w<=0||count<w))continue;
            bool valid=true;
            for(int k=start;k<=i;++k)if(!std::isfinite(x[k])){valid=false;break;}
            if(!valid)continue;
            if(op=="HHV"||op=="LLV"||op=="HHVBARS"||op=="LLVBARS"||op=="FINDHIGH"){
                bool high=op=="HHV"||op=="HHVBARS"||op=="FINDHIGH";
                double best=x[i];int besti=i;
                for(int k=i-1;k>=start;--k)if(high?x[k]>best:x[k]<best){best=x[k];besti=k;}
                out[i]=(op=="HHVBARS"||op=="LLVBARS")?i-besti:best;
            }else if(op=="SUM"||op=="MA"||op=="STD"){
                // Pairwise-independent two-pass population standard deviation.
                double total=0;for(int k=start;k<=i;++k)total+=x[k];
                bool flat=true;for(int k=start+1;k<=i;++k)if(x[k]!=x[start]){flat=false;break;}
                double mean=flat?x[start]:total/count;
                if(op=="STD"){double ss=0;for(int k=start;k<=i;++k){double d=x[k]-mean;ss+=d*d;}out[i]=std::sqrt(ss/count);}
                else out[i]=op=="MA"?mean:total;
            }else if(op=="COUNT"||op=="EVERY"){
                int positive=0;for(int k=start;k<=i;++k)positive+=yes(x[k]);
                out[i]=op=="COUNT"?positive:positive==count;
            }else throw std::runtime_error("Unknown primitive");
        }
    }
    return out;
}
