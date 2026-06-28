import React, { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { APP_NAME } from "../constants";

export default function Splash() {
  const navigate = useNavigate();
  const [progress, setProgress] = useState(0);

  useEffect(() => {
    // Elegant loading simulation
    const interval = setInterval(() => {
      setProgress((prev) => {
        if (prev >= 100) {
          clearInterval(interval);
          return 100;
        }
        return prev + 5;
      });
    }, 80);

    return () => clearInterval(interval);
  }, []);

  useEffect(() => {
    if (progress >= 100) {
      // Small timeout for smooth UX transition
      const timer = setTimeout(() => {
        const mode = import.meta.env.VITE_APP_MODE;
        if (mode === "admin") {
          navigate("/admin");
        } else {
          navigate("/home");
        }
      }, 300);
      return () => clearTimeout(timer);
    }
  }, [progress, navigate]);

  return (
    <div className="fixed inset-0 z-50 flex flex-col items-center justify-between bg-gradient-to-br from-blue-950 via-slate-900 to-blue-900 px-6 py-12 text-white">
      {/* Background Decorative Elements */}
      <div className="absolute inset-0 overflow-hidden pointer-events-none opacity-20">
        <div className="absolute -top-1/4 -left-1/4 w-96 h-96 rounded-full bg-blue-500 blur-3xl"></div>
        <div className="absolute -bottom-1/4 -right-1/4 w-96 h-96 rounded-full bg-indigo-500 blur-3xl"></div>
      </div>

      <div className="my-auto flex flex-col items-center text-center max-w-md">
        {/* Clean Custom Logo Banner */}
        <div className="mb-8 w-[min(88vw,34rem)]">
          <img src="/icons/logo.png" alt={APP_NAME} className="h-auto w-full object-contain drop-shadow-2xl" />
        </div>
      </div>

      {/* Loading Progress Section */}
      <div className="w-full max-w-xs space-y-4">
        <div className="flex justify-between text-xs font-semibold text-blue-200/60 uppercase tracking-wider">
          <span>Loading App</span>
          <span>{progress}%</span>
        </div>
        
        {/* Custom Progress Bar */}
        <div className="h-1.5 w-full rounded-full bg-white/10 overflow-hidden backdrop-blur-sm">
          <div 
            className="h-full rounded-full bg-gradient-to-r from-blue-400 to-indigo-400 transition-all duration-100 ease-out"
            style={{ width: `${progress}%` }}
          ></div>
        </div>
      </div>
    </div>
  );
}
